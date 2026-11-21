from django.conf import settings
from django.urls import include, path, re_path
from django.views.static import serve

urlpatterns = [
    path("", include("stp.urls")),
    # Only branding assets (logo) live in MEDIA_ROOT and only admins can upload them.
    re_path(r"^media/(?P<path>branding/.*)$", serve, {"document_root": settings.MEDIA_ROOT}),
]
