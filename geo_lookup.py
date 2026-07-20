# geo_lookup.py - Standalone geocoding (from original GeoLookup.cs)
import requests
import json
import config

class GeoCoder:
    @staticmethod
    def reverse_geocode(lat: float, lng: float) -> str:
        """Reverse geocode lat/lng to address."""
        url = f"https://maps.googleapis.com/maps/api/geocode/json?latlng={lat},{lng}&key={config.googlekey}"
        try:
            resp = requests.get(url)
            data = resp.json()
            if data['status'] == 'OK' and data['results']:
                return data['results'][0]['formatted_address'].replace('+', 'p')
        except Exception:
            pass
        return ""