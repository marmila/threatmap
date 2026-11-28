import logging

import geoip2.database
import geoip2.errors

import config

logger = logging.getLogger(__name__)

_reader = None


def _get_reader():
    global _reader
    if _reader is None:
        _reader = geoip2.database.Reader(config.GEOIP_DB_PATH)
    return _reader


def lookup(ip: str) -> dict | None:
    try:
        resp = _get_reader().city(ip)
    except geoip2.errors.AddressNotFoundError:
        return None
    except Exception as e:
        logger.warning("GeoIP lookup failed for %s: %s", ip, e)
        return None
    if resp.location.latitude is None or resp.location.longitude is None:
        return None
    return {
        "lat": resp.location.latitude,
        "lon": resp.location.longitude,
        "country": resp.country.name,
        "country_code": resp.country.iso_code,
        "city": resp.city.name,
    }
