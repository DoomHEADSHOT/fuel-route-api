from rest_framework import serializers

from routing.locations import LocationError, parse_location


class TripRequestSerializer(serializers.Serializer):
    """Validates the query: ?start=Chicago, IL&finish=Dallas, TX&start_fuel=1.0&reserve_fuel=0.1&stop_cost=0"""

    start = serializers.CharField(max_length=200)
    finish = serializers.CharField(max_length=200)
    # allow_null: clients often send null to mean "use the default"; validate() swaps it in.
    start_fuel = serializers.FloatField(
        required=False, allow_null=True, default=1.0, min_value=0.0, max_value=1.0,
        help_text="Fuel in the tank at departure, as a fraction (1.0 = full).",
    )
    reserve_fuel = serializers.FloatField(
        required=False, allow_null=True, default=0.1, min_value=0.0, max_value=0.5,
        help_text="Never let the tank drop below this fraction (0.1 = 50 miles).",
    )
    stop_cost = serializers.FloatField(
        required=False, allow_null=True, default=0.0, min_value=0.0, max_value=500.0,
        help_text="Dollar penalty per stop: skips stops that save less than this. 0 = cheapest fuel only; "
                  "~20 = value of ~15 min of truck + driver time.",
    )

    def validate(self, attrs):
        for name in ("start_fuel", "reserve_fuel", "stop_cost"):
            if attrs.get(name) is None:
                attrs[name] = self.fields[name].default
        if attrs["start_fuel"] < attrs["reserve_fuel"]:
            raise serializers.ValidationError(
                {"start_fuel": "Starting fuel must be at least the reserve_fuel."}
            )
        return attrs

    def validate_start(self, value):
        return self._location(value)

    def validate_finish(self, value):
        return self._location(value)

    @staticmethod
    def _location(value):
        try:
            return parse_location(value)
        except LocationError as exc:
            raise serializers.ValidationError(str(exc)) from exc
