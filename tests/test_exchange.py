from datetime import date
from decimal import Decimal
from unittest.mock import AsyncMock, patch

import pytest

from exchange import ExchangeRateService


@pytest.mark.asyncio
async def test_exchange_rate_service():
    service = ExchangeRateService()

    mock_xml = """<?xml version="1.0" encoding="UTF-8"?>
<gesmes:Envelope xmlns:gesmes="http://www.gesmes.org/xml/2002-08-01" xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref">
	<gesmes:subject>Reference rates</gesmes:subject>
	<gesmes:Sender>
		<gesmes:name>European Central Bank</gesmes:name>
	</gesmes:Sender>
	<Cube>
		<Cube time="2025-05-06">
			<Cube currency="USD" rate="1.0854"/>
			<Cube currency="GBP" rate="0.8554"/>
		</Cube>
		<Cube time="2025-05-02">
			<Cube currency="USD" rate="1.0800"/>
		</Cube>
	</Cube>
</gesmes:Envelope>
"""

    mock_response = AsyncMock()
    mock_response.status_code = 200
    mock_response.text = mock_xml
    mock_response.content = mock_xml.encode("utf-8")
    mock_response.raise_for_status = lambda: None

    with patch("httpx.AsyncClient.get", return_value=mock_response):
        await service.fetch_rates_for_year(2025)

    # Test specific date
    rate = service.get_rate(date(2025, 5, 6), "USD")
    assert rate == Decimal("1.0854")

    # Test weekend (falls back to previous available)
    rate = service.get_rate(date(2025, 5, 4), "USD")
    assert rate == Decimal("1.0800")

    # Test conversion
    amount_usd = Decimal(-100)
    amount_eur = service.convert_to_eur(amount_usd, "USD", date(2025, 5, 6))
    # -100 / 1.0854 = -92.1319...
    assert amount_eur == Decimal("-92.13")
