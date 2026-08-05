#!/usr/bin/env python3
"""Nigel weather fetcher — Open-Meteo, free, no key.

Usage:  nigel_weather.py [location]
        nigel_weather.py list          — list known locations
        nigel_weather.py random        — pick a random tropical locale

Locations: Kingston TN (default), Tahiti, Bora Bora, Barbados, Jamaica,
           Honolulu, Key West, Mo'orea, Fiji, Bali, Puerto Rico
"""
import json, sys, random, urllib.request

LOCATIONS = {
    "kingston":             (35.86, -84.52),
    "kingston tn":          (35.86, -84.52),
    "tahiti":               (-17.65, -149.43),
    "bora bora":            (-16.50, -151.75),
    "barbados":             (13.17, -59.55),
    "jamaica":              (18.11, -77.30),
    "honolulu":             (21.28, -157.83),
    "waikiki":              (21.28, -157.83),
    "key west":             (24.56, -81.78),
    "mo'orea":              (-17.54, -149.83),
    "moorea":               (-17.54, -149.83),
    "fiji":                 (-18.14, 178.44),
    "bali":                 (-8.34, 115.09),
    "puerto rico":          (18.47, -66.11),
    "st thomas":            (18.34, -64.93),
    "st croix":             (17.73, -64.75),
    "bahamas":              (25.04, -77.35),
    "bermuda":              (32.32, -64.74),
    "cayman":               (19.31, -81.38),
    "martinique":           (14.64, -61.02),
}

WMO_DESC = {
    0: "Clear", 1: "Clear", 2: "Partly cloudy", 3: "Overcast",
    45: "Foggy", 48: "Foggy",
    51: "Light drizzle", 53: "Drizzle", 55: "Heavy drizzle",
    56: "Freezing drizzle", 57: "Freezing drizzle",
    61: "Light rain", 63: "Rain", 65: "Heavy rain",
    66: "Freezing rain", 67: "Freezing rain",
    71: "Light snow", 73: "Snow", 75: "Heavy snow",
    77: "Snow grains",
    80: "Light showers", 81: "Showers", 82: "Heavy showers",
    85: "Light snow showers", 86: "Snow showers",
    95: "Thunderstorm", 96: "Thunderstorm with hail", 99: "Thunderstorm with hail",
}

def fetch_weather(lat, lon, label):
    url = (f"https://api.open-meteo.com/v1/forecast?"
           f"latitude={lat}&longitude={lon}"
           f"&current=temperature_2m,precipitation,weather_code,wind_speed_10m,relative_humidity_2m"
           f"&temperature_unit=fahrenheit")
    req = urllib.request.Request(url, headers={"User-Agent": "NigelParrot/1.0"})
    resp = urllib.request.urlopen(req, timeout=15)
    data = json.loads(resp.read())

    c = data["current"]
    wmo = c["weather_code"]
    desc = WMO_DESC.get(wmo, f"Code {wmo}")
    temp = c["temperature_2m"]
    precip = c.get("precipitation", 0)
    humidity = c["relative_humidity_2m"]
    wind = c["wind_speed_10m"]

    return {
        "label": label,
        "temp": temp,
        "code": wmo,
        "desc": desc,
        "humidity": humidity,
        "wind": wind,
        "precip": precip,
    }

def summarize_conditions(w):
    """Return a conversational weather summary — no raw numbers."""
    label = w["label"]
    temp = w["temp"]
    humidity = w["humidity"]
    code = w.get("code", 0)

    # Temperature description
    if temp >= 90:
        temp_desc = "scorching"
    elif temp >= 80:
        temp_desc = "hot"
    elif temp >= 75:
        temp_desc = "warm"
    elif temp >= 65:
        temp_desc = "mild"
    elif temp >= 50:
        temp_desc = "cool"
    elif temp >= 35:
        temp_desc = "chilly"
    else:
        temp_desc = "cold"

    # WMO weather code priority (overrides temp+humidity for dramatic weather)
    stormy = {61: "rainy", 63: "rainy", 65: "rainy",
              80: "rainy", 81: "rainy", 82: "rainy",
              95: "stormy", 96: "stormy", 99: "stormy"}
    wet = {51: "drizzly", 53: "drizzly", 55: "drizzly"}
    snow = {71: "snowy", 73: "snowy", 75: "snowy", 77: "snowy",
            85: "snowy", 86: "snowy"}
    fog = {45: "foggy", 48: "foggy"}
    sky = {0: "clear", 1: "clear", 2: "partly cloudy", 3: "overcast"}

    if code in stormy:
        return f"It's {stormy[code]} in {label}"
    if code in wet:
        return f"It's {temp_desc} and {wet[code]} in {label}"
    if code in snow:
        return f"It's {snow[code]} in {label}"
    if code in fog:
        return f"It's {temp_desc} and {fog[code]} in {label}"
    if code in sky:
        return f"It's {temp_desc} and {sky[code]} in {label}"
    return f"It's {temp_desc} in {label}"


def format_weather(w):
    """Conversational summary line + JSON for LLM enrichment."""
    return summarize_conditions(w)

def main():
    args = [a.lower().strip() for a in sys.argv[1:]]

    if not args or args[0] in ("list", "--list", "-l"):
        print("Known locations:")
        for name in sorted(LOCATIONS):
            lat, lon = LOCATIONS[name]
            print(f"  {name}: {lat}, {lon}")
        return

    if args[0] in ("random", "--random", "-r"):
        label, (lat, lon) = random.choice(list(LOCATIONS.items()))
        w = fetch_weather(lat, lon, label.title())
        # Return both the weather text and a JSON line with all data for richer LLM prompting
        print(format_weather(w))
        print(json.dumps(w))
        return

    # Try to match the input to a known location
    query = " ".join(args)
    matched = None
    for name in sorted(LOCATIONS, key=len, reverse=True):
        if name in query:
            matched = name
            break

    if matched is None:
        # Default to Kingston TN
        matched = "kingston tn"

    lat, lon = LOCATIONS[matched]
    label = matched.title()
    w = fetch_weather(lat, lon, label)
    print(format_weather(w))
    print(json.dumps(w))

if __name__ == "__main__":
    main()
