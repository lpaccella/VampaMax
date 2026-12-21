from django.contrib.auth.views import LoginView, LogoutView
from django.urls import include, path
from django.views.decorators.http import require_POST

from accounts.views import home


urlpatterns = [
    path("", home, name="home"),
    path("accounts/login/", LoginView.as_view(), name="login"),
    path("accounts/logout/", require_POST(LogoutView.as_view()), name="logout"),
    path("companies/", include("companies.urls")),
    path("companies/", include("analysis.urls")),
    path("companies/", include("inbox.urls")),
    path("notifications/", include("notifications.urls")),
]
