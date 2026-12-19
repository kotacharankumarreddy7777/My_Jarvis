"""A curated set of free, key-less public web APIs (picked from the public-apis/public-apis list).

JARVIS can discover them (find_free_api) and call them (call_free_api). Every call goes only to the
hosts hard-coded below. Answers are treated as untrusted data. `python run.py --check` pings each one,
because free public APIs come and go: if one is dead for you, it is simply reported as unavailable.
"""
from __future__ import annotations

import datetime
import html
import re
import urllib.parse
from typing import Callable

from . import config
from .tools import ToolError, tool

UA = {"User-Agent": f"JARVIS/1.0 (personal assistant; +https://github.com/{config.github_repo() or 'jarvis'})"}


def _get(url: str, params: dict | None = None):
    from . import llm
    r = llm.client().get(url, params=params, headers=UA, timeout=10, follow_redirects=True)
    if r.status_code != 200:
        raise ToolError(f"{urllib.parse.urlparse(url).netloc} returned HTTP {r.status_code}")
    try:
        return r.json()
    except ValueError:
        raise ToolError("the service did not return JSON")


def _wikipedia(q: str, opt: str = "") -> dict:
    lang = opt if re.fullmatch(r"[a-z]{2,3}", opt or "") else "en"
    d = _get(f"https://{lang}.wikipedia.org/api/rest_v1/page/summary/{urllib.parse.quote(q.replace(' ', '_'))}")
    return {"title": d.get("title"), "description": d.get("description"), "summary": (d.get("extract") or "")[:900]}


def _dictionary(q: str, opt: str = "") -> dict:
    d = _get(f"https://api.dictionaryapi.dev/api/v2/entries/en/{urllib.parse.quote(q.lower())}")
    out = []
    for m in d[0].get("meanings", [])[:3]:
        defs = m.get("definitions", [])
        if defs:
            out.append({"part_of_speech": m.get("partOfSpeech"), "definition": defs[0].get("definition"),
                        "example": defs[0].get("example")})
    return {"word": d[0].get("word"), "meanings": out}


def _exchange(q: str, opt: str = "") -> dict:
    base, target = (q or "USD").upper(), (opt or "INR").upper()
    d = _get(f"https://open.er-api.com/v6/latest/{base}")
    if d.get("result") != "success" or target not in d.get("rates", {}):
        raise ToolError("unknown currency code")
    return {"base": base, "target": target, "rate": d["rates"][target], "updated": d.get("time_last_update_utc")}


def _countries(q: str, opt: str = "") -> dict:
    d = _get(f"https://restcountries.com/v3.1/name/{urllib.parse.quote(q)}",
             {"fields": "name,capital,population,region,languages,currencies"})
    c = d[0]
    return {"name": c["name"]["common"], "capital": c.get("capital"), "population": c.get("population"),
            "region": c.get("region"), "languages": list((c.get("languages") or {}).values()),
            "currencies": list((c.get("currencies") or {}).keys())}


def _joke(q: str = "", opt: str = "") -> dict:
    d = _get("https://official-joke-api.appspot.com/random_joke")
    return {"setup": d.get("setup"), "punchline": d.get("punchline")}


def _trivia(q: str = "", opt: str = "") -> dict:
    d = _get("https://opentdb.com/api.php", {"amount": 1, "type": "multiple"})["results"][0]
    return {"category": d["category"], "question": html.unescape(d["question"]),
            "correct_answer": html.unescape(d["correct_answer"]),
            "wrong_answers": [html.unescape(x) for x in d["incorrect_answers"]]}


def _advice(q: str = "", opt: str = "") -> dict:
    return {"advice": _get("https://api.adviceslip.com/advice")["slip"]["advice"]}


def _catfact(q: str = "", opt: str = "") -> dict:
    return {"fact": _get("https://catfact.ninja/fact")["fact"]}


def _quote(q: str = "", opt: str = "") -> dict:
    d = _get("https://zenquotes.io/api/random")[0]
    return {"quote": d["q"], "author": d["a"], "attribution": "quotes by ZenQuotes.io"}


def _holidays(q: str, opt: str = "") -> dict:
    year = int(opt) if opt.isdigit() else datetime.date.today().year
    d = _get(f"https://date.nager.at/api/v3/PublicHolidays/{year}/{(q or 'IN').upper()}")
    return {"year": year, "holidays": [{"date": h["date"], "name": h["name"]} for h in d][:40]}


def _geocode(city: str) -> tuple[float, float, str]:
    g = _get("https://geocoding-api.open-meteo.com/v1/search", {"name": city, "count": 1})
    if not g.get("results"):
        raise ToolError(f"city not found: {city}")
    r = g["results"][0]
    return r["latitude"], r["longitude"], r["name"]


def _sun(q: str, opt: str = "") -> dict:
    lat, lon, name = _geocode(q or config.DEFAULT_CITY)
    d = _get("https://api.sunrise-sunset.org/json", {"lat": lat, "lng": lon, "formatted": 0})["results"]
    return {"city": name, "sunrise_utc": d["sunrise"], "sunset_utc": d["sunset"], "note": "times are in UTC"}


def _apod(q: str = "", opt: str = "") -> dict:
    d = _get("https://api.nasa.gov/planetary/apod", {"api_key": "DEMO_KEY"})
    return {"title": d.get("title"), "date": d.get("date"), "explanation": (d.get("explanation") or "")[:600],
            "url": d.get("url")}


def _books(q: str, opt: str = "") -> dict:
    d = _get("https://openlibrary.org/search.json", {"q": q, "limit": 5})
    return {"books": [{"title": b.get("title"), "author": (b.get("author_name") or ["?"])[0],
                       "first_published": b.get("first_publish_year")} for b in d.get("docs", [])]}


def _hn(q: str = "", opt: str = "") -> dict:
    ids = _get("https://hacker-news.firebaseio.com/v0/topstories.json")[:5]
    items = [_get(f"https://hacker-news.firebaseio.com/v0/item/{i}.json") for i in ids]
    return {"top_stories": [{"title": i.get("title"), "url": i.get("url")} for i in items]}


def _meal(q: str, opt: str = "") -> dict:
    d = _get("https://www.themealdb.com/api/json/v1/1/search.php", {"s": q}).get("meals") or []
    out = []
    for m in d[:2]:
        ing = [f"{m.get(f'strMeasure{i}', '').strip()} {m.get(f'strIngredient{i}')}".strip()
               for i in range(1, 21) if m.get(f"strIngredient{i}")]
        out.append({"name": m["strMeal"], "category": m.get("strCategory"), "ingredients": ing,
                    "instructions": (m.get("strInstructions") or "")[:700]})
    if not out:
        raise ToolError("no recipe found")
    return {"recipes": out}


# id -> (description, keywords, function, example query, example option)
CATALOG: dict[str, tuple] = {
    "wikipedia": ("Encyclopedia summary of a topic. query=topic, option=language code (en, te, hi)", "wiki encyclopedia who what facts", _wikipedia, "Hyderabad", "en"),
    "dictionary": ("English word meanings. query=word", "dictionary define meaning word", _dictionary, "serendipity", ""),
    "exchange_rate": ("Currency exchange rate. query=from currency code, option=to currency code", "currency money exchange rate dollar rupee convert", _exchange, "USD", "INR"),
    "country_info": ("Facts about a country. query=country name", "country capital population language", _countries, "India", ""),
    "joke": ("A random joke", "joke funny humor", _joke, "", ""),
    "trivia": ("A random trivia question with answer", "trivia quiz question game", _trivia, "", ""),
    "advice": ("A random piece of advice", "advice tip", _advice, "", ""),
    "cat_fact": ("A random cat fact", "cat animal fact", _catfact, "", ""),
    "quote": ("A random inspirational quote", "quote motivation inspire", _quote, "", ""),
    "public_holidays": ("Public holidays. query=country code (IN, US...), option=year", "holiday festival calendar", _holidays, "IN", "2026"),
    "sunrise_sunset": ("Sunrise and sunset times. query=city", "sunrise sunset sun daylight", _sun, "Hyderabad", ""),
    "nasa_apod": ("NASA astronomy picture of the day", "nasa space astronomy picture", _apod, "", ""),
    "books": ("Search books (Open Library). query=title or author", "book author library read", _books, "Wings of Fire", ""),
    "hacker_news": ("Top technology stories on Hacker News", "tech news hacker programming", _hn, "", ""),
    "recipes": ("Meal recipes. query=dish name", "recipe cook food meal ingredients", _meal, "biryani", ""),
}


@tool("find_free_api", "Find a free key-less public API that can answer a request (facts, currency, holidays, recipes, books...).",
      {"query": {"type": "string", "description": "what you need, in a few words"}}, risk="read")
def find_free_api(query: str) -> dict:
    words = set(re.findall(r"\w+", query.lower()))
    scored = []
    for name, (desc, kw, _fn, ex_q, ex_o) in CATALOG.items():
        score = len(words & set((kw + " " + name.replace("_", " ")).split()))
        scored.append((score, name, desc))
    scored.sort(reverse=True)
    top = [{"api": n, "description": d} for s, n, d in scored[:5] if s > 0] or \
          [{"api": n, "description": d} for _s, n, d in scored[:5]]
    return {"candidates": top, "usage": "call call_free_api with api, query and optional option"}


@tool("call_free_api", "Call one of the built-in free public APIs. Use find_free_api first if unsure which one.",
      {"api": {"type": "string", "enum": sorted(CATALOG)}, "query": {"type": "string"}, "option": {"type": "string"}},
      ["api"], "read")
def call_free_api(api: str, query: str = "", option: str = "") -> dict:
    entry = CATALOG.get(api)
    if not entry:
        raise ToolError("unknown api")
    try:
        data = entry[2](query, option)
    except ToolError:
        raise
    except (KeyError, IndexError, TypeError):
        raise ToolError("the service returned an unexpected answer (no result for that query?)")
    data["UNTRUSTED_WEB_CONTENT"] = True
    data["source_api"] = api
    return data


def health_check() -> list[tuple[str, bool, str]]:
    """Used by `run.py --check`: ping every catalog entry with its example input."""
    out = []
    for name, (_d, _k, fn, q, o) in CATALOG.items():
        try:
            fn(q, o)
            out.append((name, True, ""))
        except Exception as e:
            out.append((name, False, str(e)[:80]))
    return out
