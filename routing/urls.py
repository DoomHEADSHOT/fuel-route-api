from django.urls import path
from django.views.generic import RedirectView

from routing.views import TripPlanView, api_index, map_page

urlpatterns = [
    path("", RedirectView.as_view(pattern_name="trip-map"), name="home"),
    path("api/", api_index, name="api-index"),
    path("api/route/", TripPlanView.as_view(), name="trip-plan"),
    path("map/", map_page, name="trip-map"),
]
