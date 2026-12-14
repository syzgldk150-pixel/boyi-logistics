"""Capture single-token SFT decoder passes, keeping the original unpadded path for long contexts."""


def optimize(model):
    import torch

    encoder = model.llm.llm
    forward = encoder.forward_chunk
    capacity = 320
    with torch.inference_mode(), torch.autocast("cuda", cache_enabled=False):
        # CosyVoice 1 uses relative positions. Left-pad past keys only, masking all padding.
        sample = model.llm.speech_embedding.weight[:12].unsqueeze(0)
        device = sample.device
        _, initial, cnn = forward(
            sample,
            offset=0,
            required_cache_size=-1,
            att_mask=torch.ones((1, 12, 12), device=device, dtype=torch.bool).tril(),
        )
        x = sample[:, :1].clone()
        expected, expected_cache, _ = forward(
            x,
            offset=12,
            required_cache_size=-1,
            att_cache=initial,
            cnn_cache=cnn,
            att_mask=torch.ones(1, 1, 1, device=device, dtype=torch.bool),
        )
        cache = initial.new_zeros(initial.size(0), initial.size(1), capacity, initial.size(3))
        mask = torch.zeros(1, 1, capacity + 1, device=device, dtype=torch.bool)
        mask[:, :, -13:] = True
        cache[:, :, -12:] = initial

        def step():
            return forward(x, offset=capacity, required_cache_size=-1, att_cache=cache, cnn_cache=cnn, att_mask=mask)

        stream = torch.cuda.Stream()
        stream.wait_stream(torch.cuda.current_stream())
        with torch.cuda.stream(stream):
            for _ in range(3):
                step()
        torch.cuda.current_stream().wait_stream(stream)
        graph = torch.cuda.CUDAGraph()
        # Relative positions depend only on the padded size. Capture their projections once.
        pos = encoder.embed.position_encoding(offset=0, size=capacity + 1)
        projections = [layer.self_attn.linear_pos for layer in encoder.encoders]
        originals = [layer.forward for layer in projections]
        constants = [layer(pos) for layer in projections]
        stream.wait_stream(torch.cuda.current_stream())
        try:
            for layer, value in zip(projections, constants):
                layer.forward = lambda _input, value=value: value
            with torch.cuda.graph(graph, stream=stream):
                prediction, saved, new_cnn = step()
        finally:
            for layer, original in zip(projections, originals):
                layer.forward = original
        graph.replay()
        torch.testing.assert_close(expected, prediction, rtol=0.02, atol=0.04)
        torch.testing.assert_close(expected_cache, saved[:, :, -13:], rtol=0.02, atol=0.04)

    def decode(inputs, offset, required_cache_size, att_cache, cnn_cache, att_mask):
        n = att_cache.size(2)
        if inputs.size(1) != 1 or n > capacity or not n or required_cache_size != -1 or n != offset:
            return forward(
                inputs,
                offset=offset,
                required_cache_size=required_cache_size,
                att_cache=att_cache,
                cnn_cache=cnn_cache,
                att_mask=att_mask,
            )
        x.copy_(inputs)
        cache[:, :, -n:].copy_(att_cache)
        mask.zero_()
        mask[:, :, -n - 1 :] = True
        graph.replay()
        return prediction, saved[:, :, -n - 1 :], new_cnn

    decode.position_tensors = constants  # graph holds addresses only
    encoder.forward_chunk = decode

    def sample_id(scores, decoded, sampling):
        # The same top-p / top-k and repetition rule as the pinned SFT config, vectorized.
        probs = scores.float().softmax(0)
        weights, indices = probs.topk(25)
        weights[(weights.cumsum(0) - weights) >= 0.8] = 0
        choice = indices[weights.multinomial(1)].item()
        if choice in decoded[-10:]:
            probs[choice] = 0
            choice = probs.multinomial(1).item()
        return choice

    model.llm.sampling = sample_id
