"""Integration tests for Admin API endpoints."""
import pytest
import json
import io
from app import create_app


@pytest.fixture
def app():
    app = create_app()
    app.config['TESTING'] = True
    return app


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def admin_client(client):
    """Login as admin and return client with session."""
    client.post('/login', data={
        'username': 'admin-demo',
        'password': 'demo1234'
    }, follow_redirects=True)
    return client


class TestAdminAPI:
    """Tests for Admin portal API endpoints."""

    def test_stats(self, admin_client):
        """GET /api/admin/stats returns all counters."""
        resp = admin_client.get('/api/admin/stats')
        assert resp.status_code == 200
        data = resp.get_json()
        required = ['requests_total', 'pending', 'active_deliveries',
                    'fulfilled', 'fleet_available', 'litres_delivered']
        for key in required:
            assert key in data
            assert isinstance(data[key], int)
            assert data[key] >= 0

    def test_get_requests_ranked(self, admin_client):
        """GET /api/admin/requests returns ranked requests."""
        resp = admin_client.get('/api/admin/requests')
        assert resp.status_code == 200
        data = resp.get_json()
        assert 'requests' in data
        assert isinstance(data['requests'], list)

    def test_get_requests_filtered_by_status(self, admin_client):
        """GET /api/admin/requests?status= filters by status."""
        resp = admin_client.get('/api/admin/requests?status=prioritized')
        assert resp.status_code == 200
        data = resp.get_json()
        for req in data['requests']:
            assert req['status'] == 'prioritized'

    def test_get_requests_invalid_status(self, admin_client):
        """GET /api/admin/requests?status=invalid returns 400."""
        resp = admin_client.get('/api/admin/requests?status=invalid')
        assert resp.status_code == 400
        data = resp.get_json()
        assert data['field'] == 'status'

    def test_get_queue(self, admin_client):
        """GET /api/admin/queue returns FIFO intake queue."""
        resp = admin_client.get('/api/admin/queue')
        assert resp.status_code == 200
        data = resp.get_json()
        assert 'queue' in data
        assert isinstance(data['queue'], list)

    def test_get_fleet(self, admin_client):
        """GET /api/admin/fleet returns all tankers."""
        resp = admin_client.get('/api/admin/fleet')
        assert resp.status_code == 200
        data = resp.get_json()
        assert 'tankers' in data
        assert isinstance(data['tankers'], list)
        for t in data['tankers']:
            assert 'id' in t
            assert 'reg_no' in t
            assert 'capacity_l' in t
            assert 'status' in t
            assert 'driver_name' in t

    def test_update_fleet_status_valid(self, admin_client):
        """PATCH /api/admin/fleet/<id> updates tanker status."""
        resp = admin_client.get('/api/admin/fleet')
        tankers = resp.get_json()['tankers']
        if tankers:
            tanker_id = tankers[0]['id']
            for status in ['available', 'assigned', 'maintenance']:
                resp = admin_client.patch(f'/api/admin/fleet/{tanker_id}',
                                          json={'status': status})
                assert resp.status_code == 200
                assert resp.get_json()['tanker']['status'] == status

    def test_update_fleet_status_invalid(self, admin_client):
        """PATCH /api/admin/fleet/<id> rejects invalid status."""
        resp = admin_client.get('/api/admin/fleet')
        tankers = resp.get_json()['tankers']
        if tankers:
            tanker_id = tankers[0]['id']
            resp = admin_client.patch(f'/api/admin/fleet/{tanker_id}',
                                      json={'status': 'invalid'})
            assert resp.status_code == 400
            assert resp.get_json()['field'] == 'status'

    def test_update_fleet_not_found(self, admin_client):
        """PATCH /api/admin/fleet/999 returns 404."""
        resp = admin_client.patch('/api/admin/fleet/999',
                                  json={'status': 'available'})
        assert resp.status_code == 404

    def test_get_deliveries(self, admin_client):
        """GET /api/admin/deliveries returns all deliveries."""
        resp = admin_client.get('/api/admin/deliveries')
        assert resp.status_code == 200
        data = resp.get_json()
        assert 'deliveries' in data
        assert isinstance(data['deliveries'], list)

    def test_get_deliveries_filtered(self, admin_client):
        """GET /api/admin/deliveries?status= filters by status."""
        resp = admin_client.get('/api/admin/deliveries?status=fulfilled')
        assert resp.status_code == 200
        data = resp.get_json()
        for d in data['deliveries']:
            assert d['status'] == 'fulfilled'

    def test_auto_allocate(self, admin_client):
        """POST /api/admin/allocate with mode=auto runs greedy allocation."""
        resp = admin_client.post('/api/admin/allocate', json={'mode': 'auto'})
        assert resp.status_code == 200
        data = resp.get_json()
        assert 'allocations' in data
        assert 'partial' in data
        assert isinstance(data['allocations'], list)
        assert isinstance(data['partial'], list)

    def test_manual_allocate_valid(self, admin_client):
        """POST /api/admin/allocate with mode=manual allocates specific request-tanker."""
        resp = admin_client.get('/api/admin/requests')
        requests = resp.get_json()['requests']
        resp = admin_client.get('/api/admin/fleet')
        tankers = resp.get_json()['tankers']

        if requests and tankers:
            req = next((r for r in requests if r['status'] in ['requested', 'prioritized', 'partial']), None)
            tkr = next((t for t in tankers if t['status'] == 'available'), None)
            if req and tkr:
                resp = admin_client.post('/api/admin/allocate', json={
                    'mode': 'manual',
                    'request_id': req['id'],
                    'tanker_id': tkr['id']
                })
                assert resp.status_code == 200
                data = resp.get_json()
                assert 'allocations' in data

    def test_manual_allocate_invalid_request(self, admin_client):
        """POST /api/admin/allocate rejects already allocated request."""
        resp = admin_client.get('/api/admin/requests')
        requests = resp.get_json()['requests']
        resp = admin_client.get('/api/admin/fleet')
        tankers = resp.get_json()['tankers']

        if requests and tankers:
            req = next((r for r in requests if r['status'] in ['allocated', 'fulfilled']), None)
            tkr = next((t for t in tankers if t['status'] == 'available'), None)
            if req and tkr:
                resp = admin_client.post('/api/admin/allocate', json={
                    'mode': 'manual',
                    'request_id': req['id'],
                    'tanker_id': tkr['id']
                })
                assert resp.status_code == 409

    def test_manual_allocate_unavailable_tanker(self, admin_client):
        """POST /api/admin/allocate rejects unavailable tanker."""
        resp = admin_client.get('/api/admin/requests')
        requests = resp.get_json()['requests']
        resp = admin_client.get('/api/admin/fleet')
        tankers = resp.get_json()['tankers']

        if requests and tankers:
            req = next((r for r in requests if r['status'] in ['requested', 'prioritized', 'partial']), None)
            tkr = next((t for t in tankers if t['status'] != 'available'), None)
            if req and tkr:
                resp = admin_client.post('/api/admin/allocate', json={
                    'mode': 'manual',
                    'request_id': req['id'],
                    'tanker_id': tkr['id']
                })
                assert resp.status_code == 409

    def test_manual_allocate_missing_fields(self, admin_client):
        """POST /api/admin/allocate requires request_id and tanker_id for manual."""
        resp = admin_client.post('/api/admin/allocate', json={'mode': 'manual'})
        assert resp.status_code == 400
        assert resp.get_json()['field'] in ('request_id', 'tanker_id')

    def test_allocate_invalid_mode(self, admin_client):
        """POST /api/admin/allocate rejects invalid mode."""
        resp = admin_client.post('/api/admin/allocate', json={'mode': 'invalid'})
        assert resp.status_code == 400
        assert resp.get_json()['field'] == 'mode'


class TestAdminCSVExport:
    """Tests for Admin CSV export."""

    def test_export_csv(self, admin_client):
        """GET /api/admin/report returns CSV with correct headers."""
        resp = admin_client.get('/api/admin/report')
        assert resp.status_code == 200
        assert resp.headers['Content-Type'].startswith('text/csv')
        assert 'attachment' in resp.headers['Content-Disposition']
        assert 'aquapriority-report.csv' in resp.headers['Content-Disposition']

    def test_export_csv_columns(self, admin_client):
        """CSV has correct columns per API.md."""
        resp = admin_client.get('/api/admin/report')
        content = resp.get_data(as_text=True)
        lines = content.strip().split('\n')
        header = lines[0].strip()
        expected = 'request_id,locality,address,lat,lng,priority_score,status,tanker,delivery_status,planned_l,allocated_l,actual_l,route_km,route_min,assigned_at,delivered_at'
        assert header == expected

    def test_export_csv_date_filter(self, admin_client):
        """GET /api/admin/report?from=&to= filters by date."""
        resp = admin_client.get('/api/admin/report?from=2026-01-01&to=2026-12-31')
        assert resp.status_code == 200

    def test_export_csv_invalid_from(self, admin_client):
        """GET /api/admin/report?from=invalid returns 400."""
        resp = admin_client.get('/api/admin/report?from=notadate')
        assert resp.status_code == 400
        data = resp.get_json()
        assert data['field'] == 'from'

    def test_export_csv_invalid_to(self, admin_client):
        """GET /api/admin/report?to=invalid returns 400."""
        resp = admin_client.get('/api/admin/report?to=notadate')
        assert resp.status_code == 400
        assert resp.get_json()['field'] == 'to'

    def test_export_csv_invalid_range(self, admin_client):
        """GET /api/admin/report?from=2026-12-31&to=2026-01-01 returns 400."""
        resp = admin_client.get('/api/admin/report?from=2026-12-31&to=2026-01-01')
        assert resp.status_code == 400
        assert resp.get_json()['field'] == 'from'


class TestAdminDashboard:
    """Tests for Admin dashboard HTML page."""

    def test_dashboard_loads(self, admin_client):
        """GET /admin returns dashboard HTML."""
        resp = admin_client.get('/admin')
        assert resp.status_code == 200
        assert b'Dashboard' in resp.data or b'dashboard' in resp.data.lower()

    def test_dashboard_redirects_anonymous(self, client):
        """GET /admin redirects anonymous to login."""
        resp = client.get('/admin', follow_redirects=False)
        assert resp.status_code == 302
        assert '/login' in resp.headers.get('Location', '')