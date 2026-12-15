"""Routes for the station API and Django administration."""

from django.contrib import admin
from django.urls import path
from drf_spectacular.views import SpectacularAPIView

from station import views

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/v1/health", views.health),
    path("api/v1/session", views.session),
    path("api/v1/schema", SpectacularAPIView.as_view(), name="schema"),
    path("api/v1/stations", views.StationList.as_view(), name="stations"),
    path("api/v1/stations/<slug:slug>/state", views.StationState.as_view(), name="station-state"),
    path(
        "api/v1/stations/<slug:slug>/returns/source",
        views.ReturnSource.as_view(),
        name="return-source",
    ),
    path(
        "api/v1/stations/<slug:slug>/records",
        views.StationRecords.as_view(),
        name="station-records",
    ),
    path("api/v1/stations/<slug:slug>/trace", views.StationTrace.as_view(), name="station-trace"),
    path(
        "api/v1/stations/<slug:slug>/actions/<str:action>",
        views.StationAction.as_view(),
        name="station-action",
    ),
]
