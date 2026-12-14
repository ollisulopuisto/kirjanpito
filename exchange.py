import asyncio
import logging
import os
import sys
import xml.etree.ElementTree as ET
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from time import time

import httpx

# Jäsennetyt kurssit prosessin muistissa, avaimena XML:n sisältö.
#
# XML on koko EKP:n historia vuodesta 1999 (8 Mt, noin 7000 päivää), ja
# se jäsennettiin uudelleen jokaisella latauksella - 0,2 sekuntia joka
# kerta, vaikka tiedosto vaihtuu korkeintaan kerran vuorokaudessa.
# Jaetut kurssit ovat vain luettavia: get_rate ja convert_to_eur eivät
# muuta niitä, joten instanssien välinen jakaminen on turvallista.
_LOG = logging.getLogger(__name__)

_PARSED = {"key": None, "rates": None, "dates": None}


def _content_key(xml_content):
    import zlib

    return (len(xml_content), zlib.crc32(xml_content))


class ExchangeRateService:
    def __init__(self):
        self.rates: dict[date, dict[str, Decimal]] = {}
        # Päivät nousevassa järjestyksessä lähimmän edellisen haun puolitusta
        # varten. Ks. get_rate.
        self._dates = []

    async def fetch_all_rates(self):
        url = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist.xml"
        cache_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".cache")
        cache_file = os.path.join(cache_dir, "eurofxref-hist.xml")

        # Varmista välimuistihakemisto
        os.makedirs(cache_dir, exist_ok=True)

        xml_content = None
        is_testing = "PYTEST_CURRENT_TEST" in os.environ or "unittest" in sys.modules
        use_cache = False

        if not is_testing and os.path.exists(cache_file):
            file_time = os.path.getmtime(cache_file)
            # 24 tuntia = 86400 sekuntia
            if time() - file_time < 86400:
                use_cache = True
                try:
                    xml_content = await asyncio.to_thread(Path(cache_file).read_bytes)
                except OSError as exc:
                    _LOG.warning("Exchange cache read failed: %s", exc)
                    use_cache = False

        if not use_cache or xml_content is None:
            try:
                async with httpx.AsyncClient() as client:
                    response = await client.get(url)
                    response.raise_for_status()
                    xml_content = response.content
                    if not is_testing:
                        try:
                            await asyncio.to_thread(Path(cache_file).write_bytes, xml_content)
                        except OSError as exc:
                            _LOG.warning("Exchange cache write failed: %s", exc)
            except httpx.HTTPError as e:
                # Jos verkkohaku epäonnistuu, käytetään vanhaa välimuistia jos mahdollista
                if not is_testing and os.path.exists(cache_file):
                    try:
                        xml_content = await asyncio.to_thread(Path(cache_file).read_bytes)
                        print(
                            "Valuuttakurssien verkkohaku epäonnistui, käytetään vanhaa välimuistia."
                        )
                    except OSError as exc:
                        _LOG.warning("Exchange stale cache read failed: %s", exc)
                if xml_content is None:
                    print(f"Varoitus: Valuuttakurssien haku epäonnistui: {e}")
                    return

        key = _content_key(xml_content)
        if _PARSED["key"] == key:
            self.rates = _PARSED["rates"]
            self._dates = _PARSED["dates"]
            return

        try:
            root = ET.fromstring(xml_content)
            # Namespace for ECB XML
            ns = {"ns": "http://www.ecb.int/vocabulary/2002-08-01/eurofxref"}

            for cube_date in root.findall(".//ns:Cube[@time]", ns):
                try:
                    d = date.fromisoformat(cube_date.get("time"))
                except (ValueError, TypeError):
                    continue
                self.rates[d] = {}
                for cube_rate in cube_date.findall("ns:Cube[@currency]", ns):
                    currency = cube_rate.get("currency")
                    rate_val = cube_rate.get("rate")
                    if currency and rate_val:
                        try:
                            self.rates[d][currency] = Decimal(rate_val)
                        except InvalidOperation as exc:
                            _LOG.warning("Invalid exchange rate for %s: %s", currency, exc)
        except ET.ParseError as e:
            print(f"Varoitus: XML:n käsittely epäonnistui: {e}")
            return

        self._dates = sorted(self.rates)
        _PARSED.update(key=key, rates=self.rates, dates=self._dates)

    async def fetch_rates_for_year(self, year: int):
        await self.fetch_all_rates()
        # Filter is not really needed since we have everything in self.rates

    def get_rate(self, d: date, currency: str) -> Decimal:
        if d in self.rates and currency in self.rates[d]:
            return self.rates[d][currency]
        # Viikonloppuna ja pyhinä kurssia ei julkaista; käytetään lähintä
        # edellistä pankkipäivää. Aiemmin se haettiin lajittelemalla kaikki
        # noin 7000 päivää joka kutsulla - joka viikonlopun tapahtumalle
        # erikseen. Puolitushaku valmiiksi järjestetystä listasta tekee
        # saman kymmenellä vertailulla.
        import bisect

        dates = self._dates or sorted(self.rates)
        i = bisect.bisect_right(dates, d)
        if i:
            return self.rates[dates[i - 1]].get(currency)
        return None

    def convert_to_eur(self, amount: Decimal, currency: str, d: date) -> Decimal:
        if currency == "EUR":
            return amount
        rate = self.get_rate(d, currency)
        if rate:
            # Wise amount is negative for outgoing.
            # amount_eur = amount / rate
            return (amount / rate).quantize(Decimal("0.01"))
        return None
