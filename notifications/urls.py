from django.urls import path

from . import views


app_name = "notifications"

urlpatterns = [
    path("settings/", views.notification_settings, name="settings"),
    path("history/", views.notification_history, name="history"),
    path("history/<int:event_id>/resolve/", views.resolve_delivery, name="resolve"),
]
