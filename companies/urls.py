from django.urls import path

from content import views as content_views
from inventory import views as inventory_views

from . import views


app_name = "companies"

urlpatterns = [
    path("", views.company_list, name="list"),
    path("new/", views.company_create, name="create"),
    path("<int:pk>/", views.company_detail, name="detail"),
    path("<int:pk>/schedule/", views.company_schedule, name="schedule"),
    path("<int:pk>/sources/", views.company_sources, name="sources"),
    path("<int:pk>/queries/", views.company_queries, name="queries"),
    path("<int:pk>/queries/<int:query_pk>/edit/", views.company_queries, name="query_edit"),
    path("<int:pk>/inventory/", inventory_views.inventory_list, name="inventory"),
    path(
        "<int:pk>/inventory/sources/<int:source_pk>/start/",
        inventory_views.inventory_start, name="inventory_start",
    ),
    path(
        "<int:pk>/inventory/runs/<int:run_pk>/resume/",
        inventory_views.inventory_resume, name="inventory_resume",
    ),
    path(
        "<int:pk>/inventory/<int:resource_pk>/",
        inventory_views.resource_detail,
        name="inventory_detail",
    ),
    path(
        "<int:pk>/inventory/<int:resource_pk>/provenance/<int:provenance_pk>/requests/",
        content_views.provenance_requests, name="provenance_requests",
    ),
    path("<int:pk>/requests/<int:request_pk>/", content_views.permission_detail, name="permission"),
    path("<int:pk>/requests/<int:request_pk>/pages/<int:decision_pk>/", content_views.page_decision, name="pages"),
    path("<int:pk>/requests/<int:request_pk>/decide/", content_views.permission_decide, name="permission_decide"),
    path(
        "<int:pk>/requests/<int:request_pk>/attempts/<int:attempt_pk>/cancel/",
        content_views.attempt_cancel, name="attempt_cancel",
    ),
    path(
        "<int:pk>/requests/<int:request_pk>/grants/<int:grant_pk>/revoke/",
        content_views.permission_revoke, name="permission_revoke",
    ),
]
