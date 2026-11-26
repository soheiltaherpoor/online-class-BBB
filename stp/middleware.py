from django.utils import translation

from .health import healthz_response
from .models import SiteSettings


class SiteLanguageMiddleware:
    """The whole panel uses the language chosen by the administrator in the site settings."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        site = SiteSettings.load()
        request.site = site
        translation.activate(site.language)
        request.LANGUAGE_CODE = site.language
        try:
            response = self.get_response(request)
        finally:
            translation.deactivate()
        response.headers.setdefault("Content-Language", site.language)
        return response


class HealthzMiddleware:
    """Answers /healthz before host validation, so the container healthcheck (Host: 127.0.0.1) works
    whatever ALLOWED_HOSTS says."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path_info == "/healthz":
            return healthz_response()
        return self.get_response(request)
