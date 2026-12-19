"""Trip planning. JARVIS researches and prepares; YOU book and pay on the official site.

There is no free official API to book Indian trains/flights, so JARVIS does not pretend to: it builds the plan, opens the right
official/search pages pre-filled where the site supports it, shows weather, keeps your itinerary, and records the confirmation
reference (PNR/booking id) that YOU tell it. A booking is shown as 'reported by you', never as verified.
"""
from __future__ import annotations

import time
import urllib.parse
import webbrowser

from . import tools
from .memory import Memory
from .tools import ToolError, tool

STATES = ("planning", "links_opened", "booking_reported_by_user", "cancelled")


def travel_links(origin: str, dest: str, date: str = "", back: str = "") -> dict:
    q = urllib.parse.quote
    on = f" on {date}" if date else ""
    ret = f" returning {back}" if back else ""
    return {
        "flights": "https://www.google.com/travel/flights?q=" + q(f"Flights from {origin} to {dest}{on}{ret}"),
        "trains": "https://www.irctc.co.in/nget/train-search",
        "train_status": "https://enquiry.indianrail.gov.in/ntes/",
        "buses": "https://www.redbus.in/",
        "hotels": "https://www.google.com/travel/search?q=" + q(f"hotels in {dest}"),
        "maps": "https://www.google.com/maps/dir/?api=1&origin=" + q(origin) + "&destination=" + q(dest) + "&travelmode=transit",
    }


def register(mem: Memory) -> None:
    @tool("plan_trip", "Start a trip plan: saves it, gathers official booking/search links and destination weather. Does not book anything.",
          {"origin": {"type": "string"}, "destination": {"type": "string"}, "date": {"type": "string", "description": "YYYY-MM-DD"},
           "return_date": {"type": "string"}, "notes": {"type": "string"}}, ["origin", "destination"], level=1)
    def plan_trip(origin: str, destination: str, date: str = "", return_date: str = "", notes: str = "") -> dict:
        tid = mem._exec("INSERT INTO trips(ts,title,origin,dest,depart,back,state,notes) VALUES(?,?,?,?,?,?,?,?)",
                        (time.time(), f"{origin} to {destination}", origin, destination, date, return_date, "planning", notes)).lastrowid
        res = {"trip_id": tid, "state": "planning", "links": travel_links(origin, destination, date, return_date),
               "reminder": "JARVIS cannot book or pay. Use the links; OTP, CAPTCHA and payment are done by you."}
        try:
            res["destination_weather"] = tools.REGISTRY["get_weather"].fn(destination)
        except Exception as e:
            res["destination_weather"] = f"unavailable ({str(e)[:60]})"
        return res

    @tool("open_travel_site", "Open an official booking/search page for a trip: flights, trains, train_status, buses, hotels or maps.",
          {"trip_id": {"type": "integer"}, "kind": {"type": "string", "enum": ["flights", "trains", "train_status", "buses", "hotels", "maps"]}},
          level=1)
    def open_travel_site(trip_id: int, kind: str) -> dict:
        r = mem._query("SELECT origin, dest, depart, back FROM trips WHERE id=?", (trip_id,))
        if not r:
            raise ToolError("no such trip")
        url = travel_links(*r[0])[kind]
        if not webbrowser.open(url):
            raise ToolError("the browser did not open")
        mem._exec("UPDATE trips SET state='links_opened' WHERE id=? AND state='planning'", (trip_id,))
        return {"opened": url, "note": "choose and pay on the site; tell JARVIS the booking reference afterwards if you want it saved"}

    @tool("record_booking", "Save a booking reference (PNR / confirmation number) that the USER got from the provider. JARVIS cannot verify it.",
          {"trip_id": {"type": "integer"}, "provider": {"type": "string"}, "reference": {"type": "string"}, "details": {"type": "string"}},
          ["trip_id", "provider", "reference"], level=1)
    def record_booking(trip_id: int, provider: str, reference: str, details: str = "") -> dict:
        r = mem._query("SELECT notes FROM trips WHERE id=?", (trip_id,))
        if not r:
            raise ToolError("no such trip")
        line = f"[{time.strftime('%Y-%m-%d')}] {provider}: ref {reference} {details}".strip()
        mem._exec("UPDATE trips SET state='booking_reported_by_user', notes=? WHERE id=?", ((r[0][0] or "") + "\n" + line, trip_id))
        return {"recorded": line, "status": "reported by you; not verified by JARVIS"}

    @tool("list_trips", "List saved trips and their state.", {}, risk="read")
    def list_trips() -> dict:
        rows = mem._query("SELECT id, title, depart, back, state FROM trips ORDER BY id DESC LIMIT 20")
        return {"trips": [{"id": i, "title": t, "depart": d, "return": b, "state": s} for i, t, d, b, s in rows]}

    @tool("trip_itinerary", "Show the full saved details and notes of one trip.", {"trip_id": {"type": "integer"}}, risk="read")
    def trip_itinerary(trip_id: int) -> dict:
        r = mem._query("SELECT title, origin, dest, depart, back, state, notes FROM trips WHERE id=?", (trip_id,))
        if not r:
            raise ToolError("no such trip")
        t, o, d, dep, back, st, notes = r[0]
        return {"title": t, "from": o, "to": d, "depart": dep, "return": back, "state": st, "notes": notes,
                "links": travel_links(o, d, dep, back)}
