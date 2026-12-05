"""Driving stats: distance, time, speeds, hard brakes and locked clips per
trip, day, week and month, from the footage library. See ``core``."""

from .core import PERIODS, PeriodStats, TripStats, Units, compute_trips, group, total

__all__ = ["PERIODS", "PeriodStats", "TripStats", "Units", "compute_trips", "group", "total"]
