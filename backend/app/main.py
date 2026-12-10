"""Self-contained FastAPI backend. Scenarios are reproducible pseudorandom data."""
import os
import random
import secrets
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from .simulation import (BUILDINGS, ROOMS, ROOM_IDS, LINKS, EVENTS, STRATEGIES,
                         procedural_events, validate_events, simulate, observed_sensors)
from .ml import diagnose, get_model
from .command import run_mission, benchmark, ACTIONS

app=FastAPI(title='해양기지 재난 대응 시뮬레이터', version='10.0.0')
origins=[v.strip().rstrip('/') for v in os.getenv('ALLOWED_ORIGINS','http://localhost:5173,http://127.0.0.1:5173').split(',') if v.strip()]
app.add_middleware(CORSMiddleware,allow_origins=origins,allow_methods=['GET','POST'],allow_headers=['Content-Type'])

@app.get('/api/health')
def health():return {'ok':True,'version':'10.0.0', 'scenario_mode':'procedural_random', 'external_ai_api':False}

@app.get('/api/config')
def config():
    return {'buildings':[{'id':a,'name':b} for a,b in BUILDINGS],
            'rooms':ROOMS,'links':LINKS,
            'event_types':{k:{'name':v[0],'emoji':v[1],'response':v[2]} for k,v in EVENTS.items()},
            'strategies':STRATEGIES,'max_events':7,'steps':30,
            'actions':{k:{'name':v['label'],'cost':v['cost']} for k,v in ACTIONS.items()}}

@app.get('/api/model')
def model_info():return {'evaluation':get_model()['evaluation'],'source':'synthetic'}

class GenerateRequest(BaseModel):
    # No user inputs required. Optional seed is for reproducible tests only.
    seed:int|None=Field(default=None,ge=0,le=2147483647)

def decorate_events(events):
    return [{**e, 'name': EVENTS[e['type']][0], 'emoji': EVENTS[e['type']][1],
             'room_name': ROOMS[e['room']]['name'], 'building': ROOMS[e['room']]['building']}
            for e in sorted(events, key=lambda item: (item['start'], item['id']))]

@app.post('/api/scenario')
async def scenario(req: GenerateRequest | None = None):
    """Stage 1: generate and reveal all incidents. No simulation or ML work here."""
    seed = req.seed if req and req.seed is not None else secrets.randbelow(2**31)
    steps = 30
    # No external AI/LLM calls. The seed lets an experiment be reproduced.
    events = procedural_events(seed, steps=steps)
    return {'seed': seed, 'generation_mode': 'procedural_random',
            'events': decorate_events(events), 'steps': steps,
            'building_count': len(BUILDINGS), 'room_count': len(ROOMS)}

class SimulateRequest(BaseModel):
    seed: int = Field(ge=0, le=2147483647)
    events: list[dict]

@app.post('/api/simulate')
async def simulate_scenario(req: SimulateRequest):
    """Stage 2: simulate the exact previously displayed scenario."""
    try:
        events = validate_events(req.events, steps=30)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    # Preserve displayed event duration; strict range checks to prevent invalid inputs.
    for source, event in zip(req.events, events):
        duration = source.get('duration', 10)
        if type(duration) is not int or not 1 <= duration <= 30:
            raise HTTPException(status_code=422, detail='invalid duration')
        event['duration'] = duration
    return run_analysis(events, req.seed)

def run_analysis(events, seed):
    steps = 30
    result = simulate(events, steps)
    peak = max(result['history'], key=lambda frame: frame['risk'])
    observation = observed_sensors(peak, seed + 1234)
    diagnosis = diagnose(observation)
    comparisons = []
    for action in STRATEGIES:
        alternative = simulate(events, steps, intervention=action)
        comparisons.append({'strategy': action, 'name': STRATEGIES[action],
                            'score': alternative['score'], 'final_risk': alternative['final']['risk']})
    comparisons.sort(key=lambda x: x['score'])
    return {'seed': seed, 'events': decorate_events(events), 'history': result['history'],
            'final': result['final'], 'peak_minute': peak['minute'],
            'observations': observation, 'diagnosis': diagnosis,
            'comparisons': comparisons, 'recommendation': comparisons[0],
            'model_note': result['model_note'],
            'disclosure': '사고는 시드 기반 난수로 생성됩니다. 센서 진단은 서버 내부 Random Forest, 대응 정책은 관측 기반 제한적 탐색입니다. 외부 AI API는 사용하지 않습니다.'}

@app.post('/api/generate')
async def generate(req: GenerateRequest | None = None):
    """Backward-compatible one-shot endpoint for older clients."""
    generated = await scenario(req)
    result = run_analysis(generated['events'], generated['seed'])
    result['generation_mode'] = generated['generation_mode']
    return result

class ReportRequest(BaseModel):
    events:list[dict]
    diagnosis:dict
    recommendation:dict
    final:dict

@app.post('/api/report')
def report(req: ReportRequest):
    """Deterministic Korean template report; zero external network requests."""
    counts = len(req.events)
    names = ', '.join(str(e.get('name','알 수 없음'))[:50] for e in req.events[:7])
    top = req.diagnosis.get('room_predictions', [])
    labels = ', '.join(str(x.get('predicted_type','-'))[:40] for x in top[:3]) or '특이사항 없음'
    try:
        risk = float(req.final.get('risk', 0))
    except (ValueError, TypeError):
        risk = 0.0
    risk = max(0.0, min(100.0, risk))
    lines = [
        f'[사고 요약] 이번 합성 시나리오에서는 {counts}건의 사건이 생성되었습니다. 주요 유형: {names}.',
        f'[센서 관찰] 서버 내부 합성 데이터 기반 분류기의 우선 점검 유형은 {labels}입니다. 이는 실제 사고 확률이 아닙니다.',
        f'[대응 분석] 비교 대상 정책은 {str(req.recommendation.get("name", "로컬 대응 정책"))[:80]}입니다. 최종 평균 위험도는 {risk:.2f}입니다. 위험 감소와 자원 사용량을 함께 비교해야 합니다.',
        '[한계] 시설 수치, 위험도와 자원 비용은 교육용으로 가정한 값입니다. 실측 데이터 또는 실제 해양 시설의 안전 기준으로 사용할 수 없습니다.'
    ]
    return {'text': '\n\n'.join(lines), 'mode': 'local_template'}

@app.post('/api/mission')
def mission(req: SimulateRequest):
    """Run local-ML, fixed-rule, and no-response policies on the same incidents."""
    try:
        events=validate_events(req.events,steps=30)
        for src,dst in zip(req.events,events):
            duration=src.get('duration',10)
            if type(duration) is not int or not 1<=duration<=30:
                raise ValueError('invalid duration')
            dst['duration']=duration
    except (ValueError,TypeError) as exc:
        raise HTTPException(status_code=422,detail=str(exc)) from exc
    result=run_mission(events,req.seed)
    result['events']=decorate_events(events)
    return result

@app.get('/api/benchmark')
def compare_benchmark(runs:int=6, seed:int=2026):
    if not 3<=runs<=12 or not 0<=seed<=2_147_483_647:
        raise HTTPException(status_code=422,detail='runs must be 3..12')
    return benchmark(range(seed,seed+runs),lambda s:procedural_events(s,steps=30))
