/* 问题件附件：从列表行与详情里找出附件地址、判断图片、生成同源预览地址（客服页与消息中心共用，2026-12-01 由
 * customer_service.js 抽出，规则不变）。预览经 /customer-service/problems/attachments/preview 由业务账号读取原平台。 */
(() => {
  const ATTACHMENT_ORIGINS = {
    ronghui: "https://tms.ronghuiwl.com",
    yunda: "https://kyproblem.yunda56.com",
  };
  const YUNDA_ATTACHMENT_PUBLIC_ROOT = "https://kyproblem.yunda56.com/ky_problem/public/index.php";

  function cleanText(value) {
    if (value === undefined || value === null) return "";
    if (Array.isArray(value)) return value.map(cleanText).filter(Boolean).join("、");
    if (typeof value === "object") return "";
    return String(value)
      .replace(/<br\s*\/?>/gi, " ")
      .replace(/<[^>]+>/g, "")
      .replace(/\s+/g, " ")
      .trim();
  }

  function sourceValue(source, keys) {
    if (!source || typeof source !== "object") return "";
    for (const key of keys) {
      const variants = [key, key.toLowerCase(), key.toUpperCase()];
      for (const variant of variants) {
        if (Object.prototype.hasOwnProperty.call(source, variant)) {
          const value = cleanText(source[variant]);
          if (value) return value;
        }
      }
    }
    return "";
  }

  function newBrowserRequestUuid() {
    if (!window.crypto || typeof window.crypto.randomUUID !== "function") {
      throw new Error("当前浏览器无法生成安全的请求标识，本次操作未执行。");
    }
    return window.crypto.randomUUID();
  }

  function normalizeAttachmentHref(value, platform) {
    const text = cleanText(value)
      .replace(/&amp;/g, "&")
      .replace(/\\\//g, "/")
      .replace(/\\/g, "/");
    if (!text || /[\s"'<>]/.test(text)) return "";
    if (/^\/\//.test(text)) return `https:${text}`;
    if (/^https?:\/\//i.test(text)) return text;
    const origin = ATTACHMENT_ORIGINS[platform] || ATTACHMENT_ORIGINS.yunda;
    if (platform === "yunda" && (text.startsWith("/base/") || /^(base|query|issue)\//i.test(text))) {
      return `${YUNDA_ATTACHMENT_PUBLIC_ROOT}/${text.replace(/^\/+/, "")}`;
    }
    if (text.startsWith("/")) return `${origin}${text}`;
    if (/^(ky_problem|kyproblem)\//i.test(text)) return `${ATTACHMENT_ORIGINS.yunda}/${text}`;
    if (/^(static|file|upload|uploads|image|images|problem\/image)\//i.test(text)) return `${origin}/${text}`;
    return "";
  }

  function attachmentPreviewHref(sourceHref, row) {
    if (!sourceHref || !row?.platform || !row?.account_id) return sourceHref || "";
    const params = new URLSearchParams({
      platform: row.platform,
      account_id: row.account_id,
      src: sourceHref,
      request_uuid: newBrowserRequestUuid(),
    });
    return `/customer-service/problems/attachments/preview?${params.toString()}`;
  }

  function filenameFromHref(href) {
    const text = cleanText(href).split("?", 1)[0];
    const filename = text.split("/").pop() || "";
    try {
      return decodeURIComponent(filename).trim();
    } catch {
      return filename.trim();
    }
  }

  function truthyAttachmentFlag(value) {
    const text = cleanText(value).toLowerCase();
    return ["1", "true", "yes", "y", "是"].includes(text);
  }

  function isYundaAttachmentIconOnly(href) {
    const text = cleanText(href);
    if (!text) return false;
    let pathname = text;
    try {
      pathname = new URL(text, ATTACHMENT_ORIGINS.yunda).pathname;
    } catch {
      pathname = text.split("?", 1)[0];
    }
    return /\/ky_problem\/public\/static\/problem\/image\/(?:bl_attachment\d+|query-icon|empty-icon|preservation-icon|delete-icon|export-icon|cancel-icon)\.png$/i.test(
      pathname,
    );
  }

  function pushAttachmentCandidate(candidates, item, row) {
    const href = normalizeAttachmentHref(item.href, row.platform);
    if (!href || isYundaAttachmentIconOnly(href)) return;
    const label = cleanText(item.label) || filenameFromHref(href) || "附件";
    candidates.push({ href, label, isImage: Boolean(item.isImage) });
  }

  function collectStructuredAttachments(value, row, candidates) {
    if (value === undefined || value === null) return;
    if (Array.isArray(value)) {
      value.forEach((item) => collectStructuredAttachments(item, row, candidates));
      return;
    }
    if (typeof value !== "object") return;

    const href = sourceValue(value, ["attachment_path", "file_path", "path", "url", "src", "href"]);
    const label = sourceValue(value, ["old_name", "file_name", "filename", "display_name", "name", "new_name"]);
    if (href) {
      pushAttachmentCandidate(
        candidates,
        {
          href,
          label,
          isImage: truthyAttachmentFlag(sourceValue(value, ["is_image", "isImage", "image"])),
        },
        row,
      );
    }

    ["attachment", "attachments", "attach", "file_arr", "files", "images", "pics"].forEach((key) => {
      if (Object.prototype.hasOwnProperty.call(value, key)) {
        collectStructuredAttachments(value[key], row, candidates);
      }
    });
  }

  function isImageAttachment(item) {
    return Boolean(
      item.href &&
        (item.isImage ||
          /\.(?:png|jpe?g|gif|webp|bmp)(?:$|\?)/i.test(item.href || "") ||
          /\.(?:png|jpe?g|gif|webp|bmp)(?:$|\?)/i.test(item.label || "")),
    );
  }

  function collectProblemAttachments(row, details) {
    const candidates = [];
    collectStructuredAttachments(row.raw || {}, row, candidates);
    collectStructuredAttachments(details || {}, row, candidates);

    const visit = (value, key = "") => {
      if (value === undefined || value === null) return;
      if (Array.isArray(value)) {
        value.forEach((item) => visit(item, key));
        return;
      }
      if (typeof value === "object") {
        Object.entries(value).forEach(([itemKey, itemValue]) => visit(itemValue, itemKey));
        return;
      }
      const text = String(value).replace(/\\"/g, '"');
      if (!/(attach|attachment|image|img|pic|photo|scan|附件|图片)/i.test(key) && !/<img/i.test(text)) return;
      const imgSrcPattern = /<img[^>]+src=["']([^"']+)["']/gi;
      const urlPattern = /(https?:\/\/[^\s"'<>]+|\/[^\s"'<>]+?\.(?:png|jpg|jpeg|gif|webp)(?:\?[^\s"'<>]*)?)/gi;
      for (const pattern of [imgSrcPattern, urlPattern]) {
        let match = pattern.exec(text);
        while (match) {
          pushAttachmentCandidate(
            candidates,
            {
              href: match[1],
              label: filenameFromHref(match[1]) || "附件",
              isImage: /\.(?:png|jpe?g|gif|webp|bmp)(?:$|\?)/i.test(match[1]),
            },
            row,
          );
          match = pattern.exec(text);
        }
      }
    };
    visit(row.raw || {});
    visit(details || {});
    const seenHref = new Set();
    return candidates.filter((item) => {
      const key = item.href || item.label;
      if (seenHref.has(key)) return false;
      seenHref.add(key);
      return true;
    });
  }

  window.ProblemAttachments = { collect: collectProblemAttachments, isImage: isImageAttachment, previewHref: attachmentPreviewHref };
})();
