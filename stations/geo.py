"""Small geometry toolbox shared by station matching and route planning.

Trick used everywhere: convert lat/lng to 3D points on a unit sphere. Then
"within X miles" becomes "within a straight-line (chord) distance", which a
KD-tree can answer in microseconds for thousands of points at once."""

import numpy as np

EARTH_RADIUS_KM = 6371.0
EARTH_RADIUS_MI = 3958.8


def to_xyz(lat, lng) -> np.ndarray:
    """Lat/lng (degrees, scalars or arrays) -> (N, 3) points on the unit sphere."""
    lat, lng = np.radians(np.atleast_1d(lat)), np.radians(np.atleast_1d(lng))
    return np.column_stack((np.cos(lat) * np.cos(lng), np.cos(lat) * np.sin(lng), np.sin(lat)))


def chord_for(distance, radius) -> float:
    """Surface distance -> straight-line distance through the unit sphere."""
    return 2 * np.sin(distance / (2 * radius))


def surface_for(chord, radius):
    """Inverse of chord_for: straight-line distance -> surface distance."""
    return 2 * radius * np.arcsin(np.minimum(np.asarray(chord) / 2, 1.0))


def haversine(lat1, lng1, lat2, lng2, radius=EARTH_RADIUS_KM):
    """Great-circle distance; works on scalars or numpy arrays."""
    p1, p2 = np.radians(lat1), np.radians(lat2)
    dp, dl = p2 - p1, np.radians(np.asarray(lng2) - np.asarray(lng1))
    a = np.sin(dp / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dl / 2) ** 2
    return 2 * radius * np.arcsin(np.sqrt(a))


def haversine_km(lat1, lng1, lat2, lng2) -> float:
    return float(haversine(lat1, lng1, lat2, lng2, EARTH_RADIUS_KM))
