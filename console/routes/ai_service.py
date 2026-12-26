"""Same-origin Console facade. No credentials, business decisions or media on disk."""

import re

from console.services.page_tools import Get, Post


def handle_get(app, handler, path, _raw_path, query):
    if path != "/modules/ai-service":
        return False
    return Get.render_ai_service(app, handler)


def handle_post(app, handler, path, _raw_path, _query):
    if not re.fullmatch("/ai-service/[a-z]+", path):
        return False
    return Post.ai_service(app, handler, path)
