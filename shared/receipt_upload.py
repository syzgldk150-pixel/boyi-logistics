"""Image validation shared by the platform archiver and Console uploads."""
import io

MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_IMAGE_SIDE = 4000


class ImageRejected(ValueError):
    """The fetched bytes are not a usable picture."""


def normalize_image(payload: bytes, *, upload: bool = False) -> tuple[bytes, str, str]:
    """Return ``(bytes, mime, extension)``: JPEG and PNG as received, anything else as JPEG."""

    if not payload or len(payload) > MAX_IMAGE_BYTES:
        raise ImageRejected("empty or oversized image")
    from PIL import Image, ImageOps

    try:
        with Image.open(io.BytesIO(payload)) as image:
            image.verify()
        with Image.open(io.BytesIO(payload)) as image:
            image_format = (image.format or "").upper()
            width, height = image.size
            if width < 8 or height < 8 or width > 20000 or height > 20000 or width * height > 40_000_000:
                raise ImageRejected("unreasonable image size")
            if upload:
                if image_format not in {"JPEG", "PNG"} or getattr(image, "n_frames", 1) != 1:
                    raise ImageRejected("only still JPEG and PNG images")
                converted = ImageOps.exif_transpose(image).convert("RGB")
                converted.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE))
                output = io.BytesIO()
                converted.save(output, format="JPEG", quality=92)
                return output.getvalue(), "image/jpeg", "jpg"
            if image_format == "JPEG" and max(width, height) <= MAX_IMAGE_SIDE:
                return payload, "image/jpeg", "jpg"
            if image_format == "PNG" and max(width, height) <= MAX_IMAGE_SIDE:
                return payload, "image/png", "png"
            converted = image.convert("RGB")
            converted.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE))
            output = io.BytesIO()
            converted.save(output, format="JPEG", quality=90)
            return output.getvalue(), "image/jpeg", "jpg"
    except ImageRejected:
        raise
    except Exception as exc:  # noqa: BLE001 - any decoder failure means "not a picture"
        raise ImageRejected(type(exc).__name__) from None
