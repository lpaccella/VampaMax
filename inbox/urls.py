from django.urls import path

from . import views


app_name = "inbox"

urlpatterns = [
    path("<int:pk>/inbox/", views.inbox_list, name="list"),
    path(
        "<int:pk>/inbox/<int:resource_pk>/assessments/<int:assessment_pk>/",
        views.assessment_detail, name="assessment_detail",
    ),
]
