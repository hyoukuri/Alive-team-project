"""API-free release: behavior, reproducibility, validation, and resource safety."""
import pytest
from fastapi.testclient import TestClient
from app.main import app
from app.simulation import BUILDINGS, ROOMS, EVENTS

client=TestClient(app)

def test_release_health_and_config():
    status=client.get('/api/health').json()
    assert status == {'ok': True, 'version':'10.0.0', 'scenario_mode':'procedural_random', 'external_ai_api':False}
    config=client.get('/api/config').json()
    assert len(BUILDINGS)==10 and len(ROOMS)==30 and len(EVENTS)==14
    assert len(config['links'])==33
    assert config['steps']==30

def test_scenario_no_llm_and_reproducible():
    first=client.post('/api/scenario',json={'seed':2026})
    second=client.post('/api/scenario',json={'seed':2026})
    assert first.status_code==second.status_code==200
    assert first.json()==second.json()
    assert first.json()['generation_mode']=='procedural_random'
    assert not any(k in first.json() for k in ('history','policies','token_cost'))
    assert 3<=len(first.json()['events'])<=7

def test_scenario_invalid_seed():
    assert client.post('/api/scenario',json={'seed':-1}).status_code==422
    assert client.post('/api/scenario',json={'seed':2147483648}).status_code==422

def test_mission_and_local_report():
    scenario=client.post('/api/scenario',json={'seed':2026}).json()
    r=client.post('/api/mission',json={'seed':2026,'events':scenario['events']})
    assert r.status_code==200,r.text[:400]
    m=r.json()
    assert len(m['history'])==31
    assert set(m['policies'])=={'ml','rules','none'}
    assert all(len(p['history'])==31 for p in m['policies'].values())
    assert all(len(f['zones'])==30 for p in m['policies'].values() for f in p['history'])
    assert all(0<=p['resources_used']<=150 for p in m['policies'].values())
    assert m['policies']['none']['resources_used']==0
    report=client.post('/api/report',json={
        'events':m['events'], 'diagnosis':m['diagnosis'],
        'recommendation':{'name':'로컬 ML'},'final':m['final']})
    assert report.status_code==200,report.text
    assert report.json()['mode']=='local_template'
    assert '실측 데이터' in report.json()['text']

def test_reject_invalid_duration_and_room():
    scenario=client.post('/api/scenario',json={'seed':7}).json()
    payload={'seed':7,'events':scenario['events']}
    payload['events'][0]['duration']=0
    assert client.post('/api/mission',json=payload).status_code==422
    payload['events'][0]['duration']=10
    payload['events'][0]['start']=22
    payload['events'][0]['duration']=14
    assert client.post('/api/mission',json=payload).status_code==422
    payload['events'][0]['start']=0
    payload['events'][0]['duration']=10
    payload['events'][0]['room']='not-a-module'
    assert client.post('/api/mission',json=payload).status_code==422

def test_cors_local_origin():
    response=client.options('/api/scenario',headers={
        'Origin':'http://localhost:5173',
        'Access-Control-Request-Method':'POST',
        'Access-Control-Request-Headers':'content-type'})
    assert response.status_code==200,response.text
    assert response.headers.get('access-control-allow-origin')=='http://localhost:5173'

@pytest.mark.parametrize('seed',range(20))
def test_twenty_seed_scenario_checks(seed):
    a=client.post('/api/scenario',json={'seed':seed})
    b=client.post('/api/scenario',json={'seed':seed})
    assert a.status_code==b.status_code==200
    one=a.json();two=b.json()
    assert one==two
    events=one['events']
    assert 3<=len(events)<=7
    assert len({e['room'] for e in events})==len(events)
    assert all(1<=e['severity']<=5 and 0<=e['start']<=22 and 1<=e['duration']<=30 and e['start']+e['duration']<=30 for e in events)
    assert [e['start'] for e in events]==sorted(e['start'] for e in events)
