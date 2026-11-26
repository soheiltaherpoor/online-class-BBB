from django.urls import path

from . import views_panel as panel
from . import views_public as public

urlpatterns = [
    path("", public.home, name="home"),
    path("healthz", public.healthz, name="healthz"),
    path("login/", public.login_view, name="login"),
    path("logout/", public.logout_view, name="logout"),
    # public: students and instructors
    path("c/<str:token>/", public.join_page, name="join"),
    path("c/<str:token>/status/", public.join_status, name="join_status"),
    path("p/<str:progress_token>/", public.progress_page, name="progress"),
    path("instructor/", public.instructor_portal, name="instructor_portal"),
    path("instructor/logout/", public.instructor_logout, name="instructor_logout"),
    path("hooks/ended/<str:callback_token>/", public.meeting_ended_hook, name="ended_hook"),
    path("r/<str:share_token>/", public.recording_share, name="recording_share"),
    # staff panel
    path("panel/", panel.dashboard, name="dashboard"),
    path("panel/instructors/", panel.instructor_list, name="instructor_list"),
    path("panel/instructors/new/", panel.instructor_edit, name="instructor_new"),
    path("panel/instructors/<int:pk>/", panel.instructor_edit, name="instructor_edit"),
    path("panel/instructors/codes/", panel.instructor_codes_generate, name="instructor_codes_generate"),
    path("panel/instructors/<int:pk>/code/", panel.instructor_regenerate, name="instructor_code"),
    path("panel/instructors/<int:pk>/delete/", panel.instructor_delete, name="instructor_delete"),
    path("panel/rooms/", panel.room_list, name="room_list"),
    path("panel/rooms/new/", panel.room_edit, name="room_new"),
    path("panel/rooms/<int:pk>/", panel.room_detail, name="room_detail"),
    path("panel/rooms/<int:pk>/edit/", panel.room_edit, name="room_edit"),
    path("panel/rooms/<int:pk>/action/", panel.room_action, name="room_action"),
    path("panel/rooms/<int:pk>/delete/", panel.room_delete, name="room_delete"),
    path("panel/recordings/", panel.recording_list, name="recording_list"),
    path("panel/recordings/<int:pk>/<str:action>/", panel.recording_action, name="recording_action"),
    path("panel/reports/", panel.report_index, name="report_index"),
    path("panel/reports/<str:name>/", panel.report_view, name="report"),
    # administrator only
    path("panel/users/", panel.user_list, name="user_list"),
    path("panel/users/new/", panel.user_edit, name="user_new"),
    path("panel/users/<int:pk>/", panel.user_edit, name="user_edit"),
    path("panel/settings/", panel.settings_view, name="settings"),
    path("panel/statuses/", panel.reason_list, name="reason_list"),
    path("panel/statuses/new/", panel.reason_edit, name="reason_new"),
    path("panel/statuses/<int:pk>/", panel.reason_edit, name="reason_edit"),
    path("panel/statuses/<int:pk>/delete/", panel.reason_delete, name="reason_delete"),
    path("panel/audit/", panel.audit_view, name="audit"),
]
