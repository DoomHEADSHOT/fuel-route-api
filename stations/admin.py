from django.contrib import admin

from .models import FuelStation


@admin.register(FuelStation)
class FuelStationAdmin(admin.ModelAdmin):
    list_display = ("opis_id", "name", "city", "state", "price", "geo_precision")
    list_filter = ("geo_precision", "state")
    search_fields = ("name", "city")
    ordering = ("price",)
