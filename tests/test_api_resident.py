"""Integration tests for Resident API endpoints."""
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
def resident_client(client):
    """Login as resident and return client with session."""
    client.post('/login', data={
        'username': 'resident-demo',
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


class TestResidentAPI:
    """Tests for Resident portal API endpoints."""

    def test_get_requests_mine_empty(self, resident_client):
        """GET /api/requests/mine returns empty list for new user."""
        resp = resident_client.get('/api/requests/mine')
        assert resp.status_code == 200
        data = resp.get_json()
        assert 'requests' in data
        assert isinstance(data['requests'], list)

    def test_create_request_valid(self, resident_client):
        """POST /api/requests creates a valid request."""
        payload = {
            'locality': 'Kadri',
            'household_size': 4,
            'required_volume_l': 3000,
            'days_without_supply': 2,
            'storage_remaining_l': 500,
            'vulnerability': 'medical'
        }
        resp = resident_client.post('/api/requests', json=payload)
        assert resp.status_code == 201
        data = resp.get_json()
        assert 'request' in data
        req = data['request']
        assert req['locality'] == 'Kadri'
        assert req['required_volume_l'] == 3000
        assert req['status'] == 'prioritized'
        assert 'rank' in req

    def test_create_request_invalid_locality(self, resident_client):
        """POST /api/requests rejects invalid locality."""
        payload = {
            'locality': 'InvalidLocality',
            'household_size': 4,
            'required_volume_l': 3000,
            'days_without_supply': 2,
            'storage_remaining_l': 500,
            'vulnerability': 'medical'
        }
        resp = resident_client.post('/api/requests', json=payload)
        assert resp.status_code == 400
        data = resp.get_json()
        assert data['field'] == 'locality'

    def test_create_request_missing_fields(self, resident_client):
        """POST /api/requests rejects missing required fields."""
        payload = {'locality': 'Kadri'}
        resp = resident_client.post('/api/requests', json=payload)
        assert resp.status_code == 400
        data = resp.get_json()
        assert 'field' in data

    def test_create_request_invalid_vulnerability(self, resident_client):
        """POST /api/requests rejects invalid vulnerability."""
        payload = {
            'locality': 'Kadri',
            'household_size': 4,
            'required_volume_l': 3000,
            'days_without_supply': 2,
            'storage_remaining_l': 500,
            'vulnerability': 'invalid'
        }
        resp = resident_client.post('/api/requests', json=payload)
        assert resp.status_code == 400
        data = resp.get_json()
        assert data['field'] == 'vulnerability'

    def test_get_request_detail(self, resident_client):
        """GET /api/requests/<id> returns request detail with rank and deliveries."""
        # Create a request as resident
        payload = {
            'locality': 'Kadri',
            'household_size': 4,
            'required_volume_l': 3000,
            'days_without_supply': 2,
            'storage_remaining_l': 500,
            'vulnerability': 'medical'
        }
        resp = resident_client.post('/api/requests', json=payload)
        req_id = resp.get_json()['request']['id']

        # Get detail as resident
        resp = resident_client.get(f'/api/requests/{req_id}')
        assert resp.status_code == 200
        data = resp.get_json()
        assert 'request' in data
        assert 'rank' in data
        assert 'deliveries' in data

        # Get detail as admin (same client, switch account)
        resident_client.post('/login', data={'username': 'admin-demo',
                                             'password': 'demo1234'})
        resp = resident_client.get(f'/api/requests/{req_id}')
        assert resp.status_code == 200

    def test_get_request_detail_unauthorized(self, client):
        """GET /api/requests/<id> returns 403 for other users' requests."""
        # Create first resident and make a request
        import uuid
        unique1 = f'resident1_{uuid.uuid4().hex[:8]}'
        client.post('/register', json={
            'username': unique1,
            'password': 'password123',
            'full_name': 'Resident One',
            'role': 'resident',
            'locality': 'Kadri'
        })
        client.post('/login', data={'username': unique1, 'password': 'password123'})
        resp = client.post('/api/requests', json={
            'locality': 'Kadri', 'household_size': 4,
            'required_volume_l': 3000, 'days_without_supply': 2,
            'storage_remaining_l': 500, 'vulnerability': 'medical'
        })
        req_id = resp.get_json()['request']['id']

        # Create second resident
        unique2 = f'resident2_{uuid.uuid4().hex[:8]}'
        client.post('/register', json={
            'username': unique2,
            'password': 'password123',
            'full_name': 'Resident Two',
            'role': 'resident',
            'locality': 'Kadri'
        })
        client.post('/login', data={'username': unique2, 'password': 'password123'})

        # Second resident tries to access first resident's request
        resp = client.get(f'/api/requests/{req_id}')
        assert resp.status_code == 403

    def test_get_request_detail_admin(self, admin_client):
        """GET /api/requests/<id> works for admin."""
        # Create request
        from app import create_app
        app = create_app()
        with app.test_client() as client:
            client.post('/login', data={'username': 'resident-demo', 'password': 'demo1234'})
            resp = client.post('/api/requests', json={
                'locality': 'Kadri', 'household_size': 4,
                'required_volume_l': 3000, 'days_without_supply': 2,
                'storage_remaining_l': 500, 'vulnerability': 'medical'
            })
            req_id = resp.get_json()['request']['id']

        # Admin accesses
        resp = admin_client.get(f'/api/requests/{req_id}')
        assert resp.status_code == 200


class TestResidentDashboard:
    """Tests for Resident dashboard HTML page."""

    def test_dashboard_loads(self, resident_client):
        """GET / returns dashboard HTML."""
        resp = resident_client.get('/')
        assert resp.status_code == 200
        assert b'Report a water shortage' in resp.data and b'loc-map' in resp.data

    def test_landing_for_anonymous(self, client):
        """GET / shows the public landing page to visitors."""
        resp = client.get('/', follow_redirects=False)
        assert resp.status_code == 200
        assert b'Request a tanker' in resp.data and b'/register' in resp.data

    def test_staff_sent_to_their_portal(self, client):
        client.post('/login', data={'username': 'operator-demo', 'password': 'demo1234'})
        resp = client.get('/', follow_redirects=False)
        assert resp.status_code == 302 and '/operator' in resp.headers['Location']