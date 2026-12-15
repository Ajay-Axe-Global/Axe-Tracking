"""
Client parser profiles: client export file -> input rows.

All four clients use the same MyFreight shipment export today, so they share the
"myfreight" profile. If a client's export changes, give it its own module here and
point PROFILES at it; the engine is not affected.
"""
from . import myfreight

PROFILES = {
    "kuhlman": myfreight,
    "asia":    myfreight,
    "heumen":     myfreight,
    "togetthere": myfreight,
    "seashore":   myfreight,
}


def parse(client, path):
    return PROFILES.get(client, myfreight).parse(path)
