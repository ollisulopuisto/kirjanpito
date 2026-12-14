"""Exchange cache I/O must not stall the UI event loop."""
import threading
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

import exchange

XML = b'<Envelope xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref"><Cube><Cube time="2025-05-06"><Cube currency="USD" rate="1.0854"/></Cube></Cube></Envelope>'


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(exchange, '__file__', str(tmp_path / 'exchange.py'))
    monkeypatch.setattr(exchange, 'sys', SimpleNamespace(modules={}))
    monkeypatch.setattr(exchange, 'os', SimpleNamespace(path=exchange.os.path, makedirs=exchange.os.makedirs, environ={}))
    monkeypatch.setattr(exchange, '_PARSED', {'key': None, 'rates': None, 'dates': None})
    directory = tmp_path / '.cache'
    directory.mkdir()
    return directory / 'eurofxref-hist.xml'


@pytest.mark.asyncio
async def test_fresh_cache_read_runs_off_event_loop(cache, monkeypatch):
    cache.write_bytes(XML)
    main_thread = threading.get_ident()
    import builtins
    original = builtins.open
    threads = []

    def opened(path, *args, **kwargs):
        if Path(path) == cache:
            threads.append(threading.get_ident())
        return original(path, *args, **kwargs)

    # io.open backs Path.read_bytes, builtins.open backs the old implementation.
    import io
    monkeypatch.setattr(builtins, 'open', opened)
    monkeypatch.setattr(io, 'open', opened)
    service = exchange.ExchangeRateService()
    await service.fetch_all_rates()
    assert threads and all(t != main_thread for t in threads)
    assert service.rates


@pytest.mark.asyncio
async def test_network_cache_write_runs_off_event_loop(cache, monkeypatch):
    main_thread = threading.get_ident()
    import builtins
    import io
    original = builtins.open
    threads = []

    def opened(path, *args, **kwargs):
        if Path(path) == cache:
            threads.append(threading.get_ident())
        return original(path, *args, **kwargs)

    async def get(self, url):
        return httpx.Response(200, content=XML, request=httpx.Request('GET', url))

    monkeypatch.setattr(httpx.AsyncClient, 'get', get)
    monkeypatch.setattr(builtins, 'open', opened)
    monkeypatch.setattr(io, 'open', opened)
    service = exchange.ExchangeRateService()
    await service.fetch_all_rates()
    assert threads and all(t != main_thread for t in threads)
    assert cache.read_bytes() == XML
    assert service.rates


@pytest.mark.asyncio
async def test_network_failure_reads_stale_cache_off_event_loop(cache, monkeypatch):
    import builtins
    import io
    import os
    cache.write_bytes(XML)
    os.utime(cache, (1, 1))
    main_thread = threading.get_ident()
    original = builtins.open
    threads = []

    def opened(path, *args, **kwargs):
        if Path(path) == cache:
            threads.append(threading.get_ident())
        return original(path, *args, **kwargs)

    async def get(self, url):
        raise httpx.ConnectError('offline')

    monkeypatch.setattr(httpx.AsyncClient, 'get', get)
    monkeypatch.setattr(builtins, 'open', opened)
    monkeypatch.setattr(io, 'open', opened)
    service = exchange.ExchangeRateService()
    await service.fetch_all_rates()
    assert threads and all(t != main_thread for t in threads)
    assert service.rates


@pytest.mark.asyncio
async def test_cache_write_failure_does_not_discard_network_rates(cache, monkeypatch):
    async def get(self, url):
        return httpx.Response(200, content=XML, request=httpx.Request('GET', url))

    def fail_write(self, data):
        raise PermissionError('cache read-only')

    monkeypatch.setattr(httpx.AsyncClient, 'get', get)
    monkeypatch.setattr(Path, 'write_bytes', fail_write)
    service = exchange.ExchangeRateService()
    await service.fetch_all_rates()
    assert service.rates


@pytest.mark.asyncio
async def test_programming_error_is_not_silently_treated_as_network_failure(cache, monkeypatch):
    async def get(self, url):
        raise RuntimeError('programming regression')

    monkeypatch.setattr(httpx.AsyncClient, 'get', get)
    with pytest.raises(RuntimeError, match='programming regression'):
        await exchange.ExchangeRateService().fetch_all_rates()


@pytest.mark.asyncio
async def test_invalid_rate_is_skipped_with_diagnostic(cache, monkeypatch, caplog):
    broken = XML.replace(b'1.0854', b'not-a-rate')

    async def get(self, url):
        return httpx.Response(200, content=broken, request=httpx.Request('GET', url))

    monkeypatch.setattr(httpx.AsyncClient, 'get', get)
    service = exchange.ExchangeRateService()
    await service.fetch_all_rates()
    assert all('USD' not in rates for rates in service.rates.values())
    assert any('rate' in record.message.lower() for record in caplog.records)


@pytest.mark.asyncio
async def test_http_failure_without_cache_leaves_rates_empty(cache, monkeypatch, capsys):
    async def get(self, url):
        return httpx.Response(503, request=httpx.Request('GET', url))

    monkeypatch.setattr(httpx.AsyncClient, 'get', get)
    service = exchange.ExchangeRateService()
    await service.fetch_all_rates()
    assert not service.rates
    assert '503' in capsys.readouterr().out


@pytest.mark.asyncio
async def test_malformed_xml_keeps_parse_failure_explicit(cache, monkeypatch, capsys):
    async def get(self, url):
        return httpx.Response(200, content=b'<broken', request=httpx.Request('GET', url))

    monkeypatch.setattr(httpx.AsyncClient, 'get', get)
    service = exchange.ExchangeRateService()
    await service.fetch_all_rates()
    assert not service.rates
    assert 'XML' in capsys.readouterr().out
