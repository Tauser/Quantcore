"""Official exchange calendar versions copied from qualified sources (ADR 0010).

Only what each source lists is recorded; ``source_text`` keeps the source wording
so ``scripts/verify_calendar_sources.py`` can check every date against the page.
Exchanges or years without a qualified source are absent, never estimated: the
London Stock Exchange page lists holidays but not trading hours, so it is not here.
"""

from datetime import UTC, date, datetime, time

from quantcore.intelligence.market_calendar import (
    CalendarRegistry,
    CalendarSource,
    Closure,
    EarlyClose,
    ExchangeCalendar,
    Phase,
)

#: Retrieval of the official pages by the verification script on the project PC.
RETRIEVED_AT = datetime(2026, 12, 6, 4, 28, tzinfo=UTC)

_NYSE_SOURCE = CalendarSource(
    publisher="New York Stock Exchange (ICE)",
    url="https://www.nyse.com/trade/hours-calendars",
    retrieved_at=RETRIEVED_AT,
    covers="core trading session 9:30-16:00 ET, holidays and early closes 2026-2028",
)

_NYSE_CLOSURES = (
    (date(2026, 1, 1), "New Year's Day", "Thursday, January 1"),
    (date(2026, 1, 19), "Martin Luther King, Jr. Day", "Monday, January 19"),
    (date(2026, 2, 16), "Washington's Birthday", "Monday, February 16"),
    (date(2026, 4, 3), "Good Friday", "Friday, April 3"),
    (date(2026, 5, 25), "Memorial Day", "Monday, May 25"),
    (date(2026, 6, 19), "Juneteenth National Independence Day", "Friday, June 19"),
    (date(2026, 7, 3), "Independence Day (observed)", "Friday, July 3"),
    (date(2026, 9, 7), "Labor Day", "Monday, September 7"),
    (date(2026, 11, 26), "Thanksgiving Day", "Thursday, November 26"),
    (date(2026, 12, 25), "Christmas Day", "Friday, December 25"),
    (date(2027, 1, 1), "New Year's Day", "Friday, January 1"),
    (date(2027, 1, 18), "Martin Luther King, Jr. Day", "Monday, January 18"),
    (date(2027, 2, 15), "Washington's Birthday", "Monday, February 15"),
    (date(2027, 3, 26), "Good Friday", "Friday, March 26"),
    (date(2027, 5, 31), "Memorial Day", "Monday, May 31"),
    (date(2027, 6, 18), "Juneteenth (observed)", "Friday, June 18"),
    (date(2027, 7, 5), "Independence Day (observed)", "Monday, July 5"),
    (date(2027, 9, 6), "Labor Day", "Monday, September 6"),
    (date(2027, 11, 25), "Thanksgiving Day", "Thursday, November 25"),
    (date(2027, 12, 24), "Christmas Day (observed)", "Friday, December 24"),
    (date(2028, 1, 17), "Martin Luther King, Jr. Day", "Monday, January 17"),
    (date(2028, 2, 21), "Washington's Birthday", "Monday, February 21"),
    (date(2028, 4, 14), "Good Friday", "Friday, April 14"),
    (date(2028, 5, 29), "Memorial Day", "Monday, May 29"),
    (date(2028, 6, 19), "Juneteenth National Independence Day", "Monday, June 19"),
    (date(2028, 7, 4), "Independence Day", "Tuesday, July 4"),
    (date(2028, 9, 4), "Labor Day", "Monday, September 4"),
    (date(2028, 11, 23), "Thanksgiving Day", "Thursday, November 23"),
    (date(2028, 12, 25), "Christmas Day", "Monday, December 25"),
)
_NYSE_EARLY = (
    (date(2026, 11, 27), "Friday, November 27, 2026"),
    (date(2026, 12, 24), "Thursday, December 24, 2026"),
    (date(2027, 11, 26), "Friday, November 26, 2027"),
    (date(2028, 7, 3), "Monday, July 3, 2028"),
    (date(2028, 11, 24), "Friday, November 24, 2028"),
)

NYSE = ExchangeCalendar(
    exchange="XNYS",
    zone="America/New_York",
    version="2026.12.06",
    phases=(Phase(name="core", open=time(9, 30), close=time(16)),),
    coverage_start=date(2026, 1, 1),
    coverage_end=date(2028, 12, 31),
    closures=tuple(Closure(day=d, name=n, source_text=t) for d, n, t in _NYSE_CLOSURES),
    early_closes=tuple(EarlyClose(day=d, close=time(13), source_text=t) for d, t in _NYSE_EARLY),
    sources=(_NYSE_SOURCE,),
    known_at=RETRIEVED_AT,
)

_JPX_HOLIDAYS = CalendarSource(
    publisher="Japan Exchange Group (JPX)",
    url="https://www.jpx.co.jp/english/corporate/about-jpx/calendar/",
    retrieved_at=RETRIEVED_AT,
    published_on=date(2026, 2, 6),
    covers="market holidays 2026-2027",
)
_JPX_HOURS = CalendarSource(
    publisher="Japan Exchange Group (JPX)",
    url="https://www.jpx.co.jp/english/equities/trading/domestic/01.html",
    retrieved_at=RETRIEVED_AT,
    published_on=date(2024, 11, 4),
    covers="TSE cash equities: morning 9:00-11:30, afternoon 12:30-15:30 (Tokyo)",
)

_JPX_CLOSURES = (
    (date(2026, 1, 1), "New Year's Day", "Jan. 1 (Thu.)"),
    (date(2026, 1, 2), "Market Holiday", "Jan. 2 (Fri.)"),
    (date(2026, 1, 3), "Market Holiday", "Jan. 3 (Sat.)"),
    (date(2026, 1, 12), "Coming of Age Day", "Jan. 12 (Mon.)"),
    (date(2026, 2, 11), "National Foundation Day", "Feb. 11 (Wed.)"),
    (date(2026, 2, 23), "Emperor's Birthday", "Feb. 23 (Mon.)"),
    (date(2026, 3, 20), "Vernal Equinox", "Mar. 20 (Fri.)"),
    (date(2026, 4, 29), "Showa Day", "Apr. 29 (Wed.)"),
    (date(2026, 5, 3), "Constitution Memorial Day", "May 3 (Sun.)"),
    (date(2026, 5, 4), "Greenery Day", "May 4 (Mon.)"),
    (date(2026, 5, 5), "Children's Day", "May 5 (Tue.)"),
    (date(2026, 5, 6), "Constitution Memorial Day observed", "May 6 (Wed.)"),
    (date(2026, 7, 20), "Marine Day", "Jul. 20 (Mon.)"),
    (date(2026, 8, 11), "Mountain Day", "Aug. 11 (Tue.)"),
    (date(2026, 9, 21), "Respect for the Aged Day", "Sep. 21 (Mon.)"),
    (date(2026, 9, 22), "Holiday", "Sep. 22 (Tue.)"),
    (date(2026, 9, 23), "Autumnal Equinox", "Sep. 23 (Wed.)"),
    (date(2026, 10, 12), "Sports Day", "Oct. 12 (Mon.)"),
    (date(2026, 11, 3), "Culture Day", "Nov. 3 (Tue.)"),
    (date(2026, 11, 23), "Labor Thanksgiving Day", "Nov. 23 (Mon.)"),
    (date(2026, 12, 31), "Market Holiday", "Dec. 31 (Thu.)"),
    (date(2027, 1, 1), "New Year's Day", "Jan. 1 (Fri.)"),
    (date(2027, 1, 2), "Market Holiday", "Jan. 2 (Sat.)"),
    (date(2027, 1, 3), "Market Holiday", "Jan. 3 (Sun.)"),
    (date(2027, 1, 11), "Coming of Age Day", "Jan. 11 (Mon.)"),
    (date(2027, 2, 11), "National Foundation Day", "Feb. 11 (Thu.)"),
    (date(2027, 2, 23), "Emperor's Birthday", "Feb. 23 (Tue.)"),
    (date(2027, 3, 21), "Vernal Equinox", "Mar. 21 (Sun.)"),
    (date(2027, 3, 22), "Vernal Equinox observed", "Mar. 22 (Mon.)"),
    (date(2027, 4, 29), "Showa Day", "Apr. 29 (Thu.)"),
    (date(2027, 5, 3), "Constitution Memorial Day", "May 3 (Mon.)"),
    (date(2027, 5, 4), "Greenery Day", "May 4 (Tue.)"),
    (date(2027, 5, 5), "Children's Day", "May 5 (Wed.)"),
    (date(2027, 7, 19), "Marine Day", "Jul. 19 (Mon.)"),
    (date(2027, 8, 11), "Mountain Day", "Aug. 11 (Wed.)"),
    (date(2027, 9, 20), "Respect for the Aged Day", "Sep. 20 (Mon.)"),
    (date(2027, 9, 23), "Autumnal Equinox", "Sep. 23 (Thu.)"),
    (date(2027, 10, 11), "Sports Day", "Oct. 11 (Mon.)"),
    (date(2027, 11, 3), "Culture Day", "Nov. 3 (Wed.)"),
    (date(2027, 11, 23), "Labor Thanksgiving Day", "Nov. 23 (Tue.)"),
    (date(2027, 12, 31), "Market Holiday", "Dec. 31 (Fri.)"),
)

TSE = ExchangeCalendar(
    exchange="XTKS",
    zone="Asia/Tokyo",
    version="2026.12.06",
    phases=(
        Phase(name="morning", open=time(9), close=time(11, 30)),
        Phase(name="afternoon", open=time(12, 30), close=time(15, 30)),
    ),
    coverage_start=date(2026, 1, 1),
    coverage_end=date(2027, 12, 31),
    closures=tuple(Closure(day=d, name=n, source_text=t) for d, n, t in _JPX_CLOSURES),
    sources=(_JPX_HOLIDAYS, _JPX_HOURS),
    known_at=RETRIEVED_AT,
)

OFFICIAL_CALENDARS = (NYSE, TSE)


def official_registry() -> CalendarRegistry:
    return CalendarRegistry(OFFICIAL_CALENDARS)
