"""Combine loop-recorded clips into one video per trip, without re-encoding."""

from .trips import Trip, group_trips
from .join import join_trip

__all__ = ["Trip", "group_trips", "join_trip"]
