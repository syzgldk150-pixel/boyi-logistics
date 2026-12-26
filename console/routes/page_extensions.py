"""Authenticated plugin contributions on existing Console pages."""
from console.services.page_tools import Get, Post
from shared.page_extensions import page_for_path


def handle_get(app, handler, path, _raw_path, _query):
    page = page_for_path("GET", path)
    if page is None:
        return False
    Get.list_extensions(app, handler, page)
    return True


def handle_post(app, handler, path, _raw_path, _query):
    page = page_for_path("POST", path)
    if page is None:
        return False
    Post.open_extension(app, handler, page)
    return True
