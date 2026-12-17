"""Full integration tests - complete user workflows."""
import pytest
import uuid
from app import create_app


@pytest.fixture
def app():
    app = create_app()
    app.config['TESTING'] = True
    return app


@pytest.fixture
def client(app):
    return app.test_client()


class TestFullWorkflow:
    """End-to-end workflow tests."""

    def test_full_resident_to_admin_workflow(self, client):
        """Complete flow: resident submit -> admin allocate -> operator deliver -> CSV."""
        # 1. Resident registers with unique username
        unique_user = f'workflowuser_{uuid.uuid4().hex[:8]}'
        resp = client.post('/register', json={
            'username': unique_user,
            'password': 'password123',
            'full_name': 'Workflow User',
            'role': 'resident',
            'locality': 'Kadri'
        })
        assert resp.status_code == 201

        # 2. Resident logs in
        client.post('/login', data={'username': unique_user, 'password': 'password123'})

        # 3. Resident submits request
        resp = client.post('/api/requests', json={
            'locality': 'Kadri',
            'household_size': 4,
            'required_volume_l': 4000,
            'days_without_supply': 3,
            'storage_remaining_l': 200,
            'vulnerability': 'medical'
        })
        assert resp.status_code == 201
        req_id = resp.get_json()['request']['id']

        # 2. Admin views ranked board
        client.post('/login', data={'username': 'admin-demo', 'password': 'demo1234'})
        resp = client.get('/api/admin/requests')
        assert resp.status_code == 200
        requests = resp.get_json()['requests']
        our_req = next(r for r in requests if r['id'] == req_id)
        assert our_req['status'] == 'prioritized'

        # 3. Admin auto-allocates
        resp = client.post('/api/admin/allocate', json={'mode': 'auto'})
        assert resp.status_code == 200
        alloc = resp.get_json()
        assert len(alloc['allocations']) > 0
        ours = next(a for a in alloc['allocations'] if a['request_id'] == req_id)
        delivery_id = ours['delivery_id']

        # 4. Operator advances delivery to fulfilled
        client.post('/login', data={'username': 'operator-demo', 'password': 'demo1234'})
        resp = client.post(f'/api/deliveries/{delivery_id}/status',
                          json={'status': 'dispatched'})
        assert resp.status_code == 200
        resp = client.post(f'/api/deliveries/{delivery_id}/status',
                          json={'status': 'en_route'})
        assert resp.status_code == 200
        resp = client.post(f'/api/deliveries/{delivery_id}/confirm',
                          json={'actual_volume_l': 4000, 'confirmed_by': 'Test Recipient',
                                'override_reason': 'GPS unavailable in test'})
        assert resp.status_code == 200
        assert resp.get_json()['delivery']['status'] == 'fulfilled'

        # Admin verifies request fulfilled
        client.post('/login', data={'username': 'admin-demo', 'password': 'demo1234'})
        resp = client.get('/api/admin/requests')
        req = next(r for r in resp.get_json()['requests'] if r['id'] == req_id)
        assert req['status'] == 'fulfilled'

        # CSV export includes our request
        resp = client.get('/api/admin/report')
        assert resp.status_code == 200
        assert str(req_id) in resp.get_data(as_text=True)

    def test_partial_allocation_workflow(self, client):
        """Test partial allocation and re-allocation."""
        # Login as admin
        client.post('/login', data={'username': 'admin-demo', 'password': 'demo1234'})

        # Create a request that needs more than largest tanker
        unique_user = f'partialuser_{uuid.uuid4().hex[:8]}'
        client.post('/register', json={
            'username': unique_user,
            'password': 'password123',
            'full_name': 'Partial User',
            'role': 'resident',
            'locality': 'Kadri'
        })
        client.post('/login', data={'username': unique_user, 'password': 'password123'})
        resp = client.post('/api/requests', json={
            'locality': 'Kadri',
            'household_size': 10,
            'required_volume_l': 15000,  # More than largest tanker (10000)
            'days_without_supply': 5,
            'storage_remaining_l': 100,
            'vulnerability': 'medical'
        })
        assert resp.status_code == 201
        req_id = resp.get_json()['request']['id']

        # Admin allocates
        client.post('/login', data={'username': 'admin-demo', 'password': 'demo1234'})
        resp = client.post('/api/admin/allocate', json={'mode': 'auto'})
        assert resp.status_code == 200
        data = resp.get_json()

        # Should have partial allocation
        assert len(data['partial']) > 0
        partial = data['partial'][0]
        assert partial['request_id'] == req_id
        assert partial['pending_l'] > 0

        # Request status should be 'partial'
        resp = client.get('/api/admin/requests')
        req = next(r for r in resp.get_json()['requests'] if r['id'] == req_id)
        assert req['status'] == 'partial'

        # Admin manually allocates remaining
        resp = client.get('/api/admin/fleet')
        tankers = resp.get_json()['tankers']
        available = [t for t in tankers if t['status'] == 'available']
        if available:
            resp = client.post('/api/admin/allocate', json={
                'mode': 'manual',
                'request_id': req_id,
                'tanker_id': available[0]['id']
            })
            assert resp.status_code == 200

    def test_concurrent_requests_ranking(self, client):
        """Multiple requests ranked correctly by priority."""
        client.post('/login', data={'username': 'resident-demo', 'password': 'demo1234'})

        # Create 3 requests with different priorities
        requests_data = [
            {'locality': 'Kadri', 'household_size': 5, 'required_volume_l': 4000,
             'days_without_supply': 3, 'storage_remaining_l': 200, 'vulnerability': 'medical'},
            {'locality': 'Pandeshwar', 'household_size': 2, 'required_volume_l': 2000,
             'days_without_supply': 1, 'storage_remaining_l': 500, 'vulnerability': 'none'},
            {'locality': 'Bejai', 'household_size': 8, 'required_volume_l': 6000,
             'days_without_supply': 7, 'storage_remaining_l': 50, 'vulnerability': 'elderly'},
        ]

        req_ids = []
        for rd in requests_data:
            resp = client.post('/api/requests', json=rd)
            assert resp.status_code == 201
            req_ids.append(resp.get_json()['request']['id'])

        # Admin views ranked board
        client.post('/login', data={'username': 'admin-demo', 'password': 'demo1234'})
        resp = client.get('/api/admin/requests')
        requests = resp.get_json()['requests']

        # Verify ranking order (highest priority first)
        our_requests = [r for r in requests if r['id'] in req_ids]
        scores = [r['priority_score'] for r in our_requests]
        assert scores == sorted(scores, reverse=True)  # Descending order