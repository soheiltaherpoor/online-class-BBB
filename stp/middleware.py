from django.utils import translation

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
