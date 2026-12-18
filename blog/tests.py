import base64
import hashlib
import os
from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase

from .models import PortfolioSnapshot, StockQuoteHistory
from .views import stock_trailing_30d_performance

TEST_DASHBOARD_PASSWORD = 'test-dashboard-password'
TEST_DASHBOARD_PASSWORD_HASH = 'sha256$%s' % hashlib.sha256(TEST_DASHBOARD_PASSWORD.encode('utf-8')).hexdigest()


def auth_header(password=TEST_DASHBOARD_PASSWORD):
    credentials = base64.b64encode(('hashen:%s' % password).encode('utf-8')).decode('ascii')
    return {'HTTP_AUTHORIZATION': 'Basic %s' % credentials}


class DashboardAuthTests(TestCase):
    @patch.dict(os.environ, {'HASHEN_DASHBOARD_PASSWORD_HASH': TEST_DASHBOARD_PASSWORD_HASH})
    def test_dashboard_requires_basic_auth(self):
        response = self.client.get('/dashboard/')
        self.assertEqual(response.status_code, 401)
        self.assertIn('Basic realm="Hashen private dashboard"', response['WWW-Authenticate'])

    @patch.dict(os.environ, {'HASHEN_DASHBOARD_PASSWORD_HASH': TEST_DASHBOARD_PASSWORD_HASH})
    def test_dashboard_rejects_old_default_password(self):
        response = self.client.get('/dashboard/', **auth_header('hashen123'))
        self.assertEqual(response.status_code, 401)

    @patch.dict(os.environ, {'HASHEN_DASHBOARD_PASSWORD_HASH': TEST_DASHBOARD_PASSWORD_HASH})
    def test_dashboard_accepts_configured_password_hash(self):
        response = self.client.get('/dashboard/', **auth_header())
        self.assertEqual(response.status_code, 200)


class PortfolioSnapshotLockTests(TestCase):
    @patch.dict(os.environ, {'HASHEN_DASHBOARD_PASSWORD_HASH': TEST_DASHBOARD_PASSWORD_HASH})
    @patch('blog.views.capture_report_share_price_history')
    @patch('blog.views.django_timezone.localdate')
    def test_month_end_lock_updates_current_mtd_snapshot(self, localdate, capture_prices):
        localdate.return_value = date(2026, 10, 3)
        capture_prices.return_value = {'saved': 0, 'failed': 0}

        response = self.client.post(
            '/api/portfolio-snapshot/',
            data={
                'action': 'lock_month_end',
                'snapshot_date': '2026-09-30',
                'cash_chf': '100.40',
                'stocks_chf': '200.50',
                'bitcoin_chf': '300.60',
                'bitcoin_amount': '0.42082719',
                'notes': 'Confirmed close.',
            },
            content_type='application/json',
            **auth_header()
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload['status'], 'ok')
        self.assertEqual(payload['snapshot']['date'], '2026-09-30')
        self.assertTrue(payload['snapshot']['locked'])
        self.assertEqual(payload['current']['date'], '2026-10-03')
        self.assertEqual(payload['current']['total_chf'], 602.0)

        september = PortfolioSnapshot.objects.get(snapshot_date=date(2026, 9, 30))
        october = PortfolioSnapshot.objects.get(snapshot_date=date(2026, 10, 3))
        self.assertTrue(september.locked)
        self.assertFalse(october.locked)
        self.assertEqual(october.cash_chf, september.cash_chf)
        self.assertEqual(october.stocks_chf, september.stocks_chf)
        self.assertEqual(october.bitcoin_chf, september.bitcoin_chf)

        snapshot_response = self.client.get('/api/portfolio-snapshot/', **auth_header())
        self.assertEqual(snapshot_response.status_code, 200)
        snapshot_payload = snapshot_response.json()
        self.assertFalse(snapshot_payload['pending_month_end'])

        progression_response = self.client.get('/api/wealth-progression/', **auth_header())
        self.assertEqual(progression_response.status_code, 200)
        progression_payload = progression_response.json()
        mtd_periods = [period for period in progression_payload['periods'] if period['is_current_mtd']]
        self.assertEqual(len(mtd_periods), 1)
        self.assertEqual(mtd_periods[0]['date'], '03.10.2026')
        self.assertEqual(mtd_periods[0]['total_chf'], 602.0)


class StockPerformanceTests(TestCase):
    @patch('blog.views.django_timezone.localdate')
    def test_trailing_30_day_performance_uses_saved_history(self, localdate):
        localdate.return_value = date(2026, 9, 12)
        StockQuoteHistory.objects.create(
            ticker='MSTR',
            symbol='MSTR',
            quote_date=date(2026, 8, 13),
            price='100.000000',
            currency='USD',
            source='Test',
        )

        performance = stock_trailing_30d_performance(
            {'ticker': 'MSTR', 'symbol': 'MSTR'},
            Decimal('125'),
            'USD',
        )

        self.assertIsNotNone(performance)
        self.assertEqual(performance['start_date'], date(2026, 8, 13))
        self.assertEqual(performance['pct'], Decimal('25.00'))


class DrawdownTests(TestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()

    def test_drawdown_series_tracks_running_high(self):
        from .views import build_drawdown_series
        points = [
            {'date': date(2026, 1, 1), 'close': 100.0},
            {'date': date(2026, 1, 2), 'close': 200.0},
            {'date': date(2026, 1, 3), 'close': 50.0},
            {'date': date(2026, 1, 4), 'close': 100.0},
        ]
        series = build_drawdown_series(points)
        self.assertEqual(series['drawdowns'], [0.0, 0.0, -75.0, -50.0])
        self.assertEqual(series['summary']['ath'], 200.0)
        self.assertEqual(series['summary']['ath_date'], '2026-01-02')
        self.assertEqual(series['summary']['days_since_ath'], 2)
        self.assertEqual(series['summary']['max_drawdown'], -75.0)
        self.assertEqual(series['summary']['max_drawdown_date'], '2026-01-03')

    def test_drawdown_series_keeps_high_from_before_display_window(self):
        from .views import build_drawdown_series
        points = [
            {'date': date(2025, 12, 1), 'close': 400.0},
            {'date': date(2026, 1, 1), 'close': 100.0},
        ]
        series = build_drawdown_series(points, display_start=date(2026, 1, 1))
        self.assertEqual(series['dates'], ['2026-01-01'])
        self.assertEqual(series['drawdowns'], [-75.0])

    @patch.dict(os.environ, {'HASHEN_DASHBOARD_PASSWORD_HASH': TEST_DASHBOARD_PASSWORD_HASH})
    @patch('blog.views._fetch_yahoo_daily_series')
    def test_drawdown_endpoint_returns_asset_and_benchmark(self, fetch_series):
        fetch_series.side_effect = lambda symbol, start, timeout=8: [
            {'date': date(2026, 1, 1), 'close': 10.0},
            {'date': date(2026, 1, 2), 'close': 5.0 if symbol == 'MSTR' else 8.0},
        ]
        response = self.client.get('/api/drawdown/mstr/', **auth_header())
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload['asset']['ticker'], 'MSTR')
        self.assertEqual(payload['asset']['summary']['drawdown'], -50.0)
        self.assertEqual(payload['benchmark']['ticker'], 'BTC')
        self.assertEqual(payload['benchmark']['summary']['drawdown'], -20.0)

        bitcoin = self.client.get('/api/drawdown/bitcoin/', **auth_header()).json()
        self.assertIsNone(bitcoin['benchmark'])
        self.assertEqual(self.client.get('/api/drawdown/nope/', **auth_header()).status_code, 404)
        self.assertEqual(self.client.get('/api/drawdown/mstr/').status_code, 401)
