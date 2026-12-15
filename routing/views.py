import time
from urllib.parse import urlencode

from django.shortcuts import render
from django.urls import reverse
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.generics import GenericAPIView
from rest_framework.response import Response

from routing.optimizer import NoFeasiblePlan
from routing.ors import RoutingError
from routing.serializers import TripRequestSerializer
from routing.services import plan_trip


@api_view(["GET"])
def api_index(request):
    """What this API offers, with a ready-to-use example."""
    example = f"{reverse('trip-plan')}?{urlencode({'start': 'Chicago, IL', 'finish': 'Dallas, TX'})}"
    return Response({
        "endpoints": {
            "plan_trip": {
                "url": request.build_absolute_uri(reverse("trip-plan")),
                "methods": ["GET", "POST"],
                "parameters": {
                    "start": "required. 'City, ST' (e.g. 'Chicago, IL') or 'lat,lng'",
                    "finish": "required. Same format as start",
                    "start_fuel": "optional. Tank at departure, 0 to 1 (default 1 = full)",
                    "reserve_fuel": "optional. Never let the tank drop below this, 0 to 0.5 (default 0.1 = 50 miles)",
                    "stop_cost": "optional. Dollar penalty per stop, 0 to 500 (default 0 = cheapest fuel only). E.g. 5 skips top-ups that save less than $5",
                },
                "example": request.build_absolute_uri(example),
            },
            "map": request.build_absolute_uri(reverse("trip-map")),
        },
        "vehicle": {"range_miles": 500, "miles_per_gallon": 10},
    })


class TripPlanView(GenericAPIView):
    """
    Cheapest fuel stops between two US locations.

    GET /api/route/?start=Chicago, IL&finish=Dallas, TX[&start_fuel=1.0][&reserve_fuel=0.1][&stop_cost=0]
    (POST with the same fields as JSON also works.)
    """

    # Declaring the serializer lets DRF's browsable API draw a real form (one input per
    # field) instead of a raw JSON text box, and documents the inputs in one place.
    serializer_class = TripRequestSerializer

    def get(self, request):
        return self._handle(request.query_params)

    def post(self, request):
        return self._handle(request.data)

    def _handle(self, data):
        started = time.perf_counter()
        serializer = self.get_serializer(data=data)
        serializer.is_valid(raise_exception=True)  # -> 400 with field errors
        params = serializer.validated_data

        try:
            result = plan_trip(params["start"], params["finish"], params["start_fuel"],
                               params["reserve_fuel"], params["stop_cost"])
        except NoFeasiblePlan as exc:
            return Response({"error": str(exc)}, status=status.HTTP_422_UNPROCESSABLE_ENTITY)
        except RoutingError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_502_BAD_GATEWAY)

        # Whole request time: input parsing + route + stations + optimizer + response shaping.
        result["meta"]["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 1)
        query = urlencode({k: data[k] for k in ("start", "finish", "start_fuel", "reserve_fuel", "stop_cost")
                           if data.get(k) is not None})
        result["map_url"] = self.request.build_absolute_uri(f"{reverse('trip-map')}?{query}")
        return Response(result)


def map_page(request):
    """A small Leaflet page that calls the API above and draws the answer."""
    return render(request, "routing/map.html")
