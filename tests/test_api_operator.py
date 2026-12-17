"""Integration tests for Operator API endpoints."""
import pytest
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
def operator_client(client):
    """Login as operator and return client with session."""
    client.post('/login', data={
        'username': 'operator-demo',
        'password': 'demo1234'
    }, follow_redirects=True)
    return client


@pytest.fixture
def admin_client(client):
    """Login as admin and return client with session."""
    client.post('/login', data={
        'username': 'admin-demo',
        'password': 'demo1234'
    }, follow_redirects=True)
    return client


class TestOperatorAPI:
    """Tests for Operator portal API endpoints."""

    def test_get_assigned_deliveries_empty(self, operator_client):
        """GET /api/deliveries/assigned returns empty list for new operator."""
        resp = operator_client.get('/api/deliveries/assigned')
        assert resp.status_code == 200
        data = resp.get_json()
        assert 'deliveries' in data
        assert isinstance(data['deliveries'], list)

    def test_get_assigned_deliveries_with_data(self, operator_client, admin_client):
        """GET /api/deliveries/assigned returns assigned deliveries."""
        # Create a delivery as admin
        resp = admin_client.post('/api/admin/allocate', json={'mode': 'auto'})
        if resp.status_code == 200 and resp.get_json()['allocations']:
            delivery_id = resp.get_json()['allocations'][0]['request_id']
            # Now check operator sees it
            resp = operator_client.get('/api/deliveries/assigned')
            assert resp.status_code == 200
            data = resp.get_json()
            assert 'deliveries' in data

    def test_update_delivery_status_valid(self, operator_client, admin_client):
        """POST /api/deliveries/<id>/status advances status correctly."""
        # Create delivery first
        admin_client.post('/login', data={'username': 'admin-demo', 'password': 'demo1234'})
        resp = admin_client.post('/api/admin/allocate', json={'mode': 'auto'})
        if resp.status_code == 200 and resp.get_json()['allocations']:
            delivery_id = resp.get_json()['allocations'][0]['request_id']

            # Check delivery exists
            delivery_resp = operator_client.get('/api/deliveries/assigned')
            deliveries = delivery_resp.get_json()['deliveries']
            if deliveries:
                delivery_id = deliveries[0]['id']

                # Advance: prioritized -> dispatched
                resp = operator_client.post(f'/api/deliveries/{delivery_id}/status',
                                          json={'status': 'dispatched'})
                assert resp.status_code == 200
                assert resp.get_json()['delivery']['status'] == 'dispatched'

                # Advance: dispatched -> en_route
                resp = operator_client.post(f'/api/deliveries/{delivery_id}/status',
                                          json={'status': 'en_route'})
                assert resp.status_code == 200
                assert resp.get_json()['delivery']['status'] == 'en_route'

    def test_update_delivery_status_invalid_transition(self, client):
        """POST /api/deliveries/<id>/status rejects skipping a step."""
        did = _assigned_delivery(client)
        resp = client.post(f'/api/deliveries/{did}/status', json={'status': 'en_route'})
        assert resp.status_code == 400
        assert "dispatched" in resp.get_json()['error']

    def test_update_delivery_status_invalid_status(self, client):
        """POST /api/deliveries/<id>/status rejects unknown statuses and 'fulfilled'."""
        did = _assigned_delivery(client)
        assert client.post(f'/api/deliveries/{did}/status',
                           json={'status': 'teleported'}).status_code == 400
        for s in ('dispatched', 'en_route'):
            client.post(f'/api/deliveries/{did}/status', json={'status': s})
        resp = client.post(f'/api/deliveries/{did}/status', json={'status': 'fulfilled'})
        assert resp.status_code == 400  # only /confirm can finish a delivery

    def test_confirm_delivery_valid(self, client):
        """POST /api/deliveries/<id>/confirm records actual volume and recipient."""
        did, dest = _en_route(client)
        resp = client.post(f'/api/deliveries/{did}/confirm', json={
            'actual_volume_l': 2500, 'confirmed_by': 'Asha', 'lat': dest[0], 'lng': dest[1]})
        assert resp.status_code == 200, resp.get_json()
        d = resp.get_json()['delivery']
        assert d['status'] == 'fulfilled' and d['actual_volume_l'] == 2500
        assert d['confirmed_by'] == 'Asha'
        again = client.post(f'/api/deliveries/{did}/confirm', json={
            'actual_volume_l': 2500, 'confirmed_by': 'Asha', 'lat': dest[0], 'lng': dest[1]})
        assert again.status_code == 409

    def test_confirm_delivery_invalid_volume(self, client):
        """POST /api/deliveries/<id>/confirm rejects actual > allocated, 0 and decimals."""
        did, dest = _en_route(client)
        for vol in (999999, 0, '12.5'):
            resp = client.post(f'/api/deliveries/{did}/confirm', json={
                'actual_volume_l': vol, 'confirmed_by': 'Asha', 'lat': dest[0], 'lng': dest[1]})
            assert resp.status_code == 400
            assert resp.get_json()['field'] == 'actual_volume_l'

    def test_confirm_delivery_missing_fields(self, client):
        """POST /api/deliveries/<id>/confirm requires actual_volume_l and confirmed_by."""
        did, dest = _en_route(client)
        resp = client.post(f'/api/deliveries/{did}/confirm', json={'confirmed_by': 'Asha'})
        assert resp.get_json()['field'] == 'actual_volume_l'
        resp = client.post(f'/api/deliveries/{did}/confirm', json={'actual_volume_l': 100})
        assert resp.get_json()['field'] == 'confirmed_by'


def _login(client, user):
    client.post('/login', data={'username': user, 'password': 'demo1234'})


def _assigned_delivery(client, litres=2500, lat=12.8800, lng=74.8420):
    """Resident files a request, admin allocates, operator is logged in."""
    _login(client, 'resident-demo')
    r = client.post('/api/requests', json={
        'household_size': 4, 'required_volume_l': litres, 'days_without_supply': 3,
        'storage_remaining_l': 0, 'vulnerability': 'elderly', 'lat': lat, 'lng': lng})
    assert r.status_code == 201, r.get_json()
    _login(client, 'admin-demo')
    allocs = client.post('/api/admin/allocate', json={'mode': 'auto'}).get_json()['allocations']
    assert allocs
    _login(client, 'operator-demo')
    return allocs[0]['delivery_id']


def _en_route(client, **kw):
    did = _assigned_delivery(client, **kw)
    for s in ('dispatched', 'en_route'):
        assert client.post(f'/api/deliveries/{did}/status', json={'status': s}).status_code == 200
    d = {x['id']: x for x in client.get('/api/deliveries/assigned').get_json()['deliveries']}[did]
    return did, (d['dest_lat'], d['dest_lng'])


class TestOperatorDashboard:
    """Tests for Operator dashboard HTML page."""

    def test_dashboard_loads(self, operator_client):
        """GET /operator returns dashboard HTML."""
        resp = operator_client.get('/operator')
        assert resp.status_code == 200
        # Check for content that exists in the operator dashboard
        assert b'Operator Portal' in resp.data or b'no deliveries' in resp.data.lower()

    def test_dashboard_redirects_anonymous(self, client):
        """GET /operator redirects anonymous to login."""
        resp = client.get('/operator', follow_redirects=False)
        assert resp.status_code == 302
        assert '/login' in resp.headers.get('Location', '')