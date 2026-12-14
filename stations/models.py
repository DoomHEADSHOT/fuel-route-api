from django.db import models


class FuelStation(models.Model):
    class GeoPrecision(models.TextChoices):
        STATION = "station", "Exact station (OpenStreetMap)"
        EXIT = "exit", "Highway exit (OpenStreetMap)"
        CITY = "city", "City center"
        NONE = "none", "Unknown"

    opis_id = models.PositiveIntegerField(unique=True)
    name = models.CharField(max_length=255)
    address = models.CharField(max_length=255)
    city = models.CharField(max_length=100)
    state = models.CharField(max_length=2)
    rack_id = models.PositiveIntegerField()
    price = models.DecimalField(max_digits=6, decimal_places=3)
    latitude = models.FloatField(null=True, blank=True)
    longitude = models.FloatField(null=True, blank=True)
    geo_precision = models.CharField(
        max_length=10, choices=GeoPrecision.choices, default=GeoPrecision.NONE
    )

    class Meta:
        indexes = [models.Index(fields=["state", "city"])]

    def __str__(self):
        return f"{self.name} ({self.city}, {self.state}) ${self.price}"
