from django.urls import path

from . import views


app_name = "analysis"

urlpatterns = [
    path("<int:pk>/budget/", views.budget, name="budget"),
    path("<int:pk>/analysis/", views.batch_list, name="batches"),
    path("<int:pk>/analysis/<int:batch_pk>/", views.batch_detail, name="batch"),
]
