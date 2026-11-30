def site(request):
    site_obj = getattr(request, "site", None)
    return {
        "site": site_obj,
        "is_rtl": bool(site_obj and site_obj.language == "fa"),
        "is_admin_role": bool(
            getattr(request, "user", None)
            and request.user.is_authenticated
            and request.user.is_admin_role
        ),
        "is_viewer": bool(
            getattr(request, "user", None)
            and request.user.is_authenticated
            and request.user.is_viewer
        ),
    }
