from django.urls import path

from . import views

urlpatterns = [
    path("clients/bulk", views.ClientBulkView.as_view()),
    path("patients/bulk", views.PatientBulkView.as_view()),
]
