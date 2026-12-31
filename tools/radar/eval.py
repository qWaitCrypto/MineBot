from __future__ import annotations

import argparse
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from tools.radar.representations import LEGEND, REPRESENTATIONS, questions
from tools.radar.world import World, load_positions


def build_prompt(world: World, pos: dict[str, Any], rep_name: str, bank: list[dict] | None = None) -> tuple[str,list[dict]]:
    bank=bank if bank is not None else questions(world,pos,float(pos.get('yaw',0)))
    rep=REPRESENTATIONS[rep_name](world,pos,float(pos.get('yaw',0)))
    legend = '' if rep_name == 'combined' else f'Legend: {LEGEND}\n\n'
    prompt=(f"Position: x={pos['x']} y={pos['y']} z={pos['z']}; facing compass={_facing(float(pos.get('yaw',0)))}.\n"
            f"\n{legend}Spatial representation:\n{rep}\n\n"
            "Answer every question from the representation only. Return ONLY a JSON object mapping each question id to its answer. "
            "For locations use {direction,distance}; for boolean questions use true/false; unknown values must be null.\n"
            +json.dumps([{ 'id':q['id'],'question':q['question']} for q in bank],separators=(',',':')))
    return prompt,bank


def _facing(yaw: float) -> str:
    from tools.radar.representations import _facing as convert
    return convert(yaw)


def _endpoint(base: str) -> str:
    base=base.rstrip('/')
    return base if base.endswith('/chat/completions') else base+'/chat/completions'


def _request(prompt: str, model: str, key: str, base_url: str, timeout: float=300, attempts: int=3) -> tuple[dict,float,int,int]:
    body=json.dumps({'model':model,'messages':[{'role':'user','content':prompt}],
                     'response_format':{'type':'json_object'}}).encode()
    req=urllib.request.Request(_endpoint(base_url),data=body,headers={'Content-Type':'application/json','Authorization':f'Bearer {key}'},method='POST')
    for attempt in range(attempts):
        start=time.perf_counter()
        try:
            with urllib.request.urlopen(req,timeout=timeout) as response:
                payload=json.loads(response.read())
            break
        except (urllib.error.URLError,TimeoutError) as exc:
            if attempt+1==attempts: raise RuntimeError(f'LLM request failed: {exc.__class__.__name__}') from None
    latency=(time.perf_counter()-start)*1000
    content=payload['choices'][0]['message']['content']
    try: parsed=json.loads(content)
    except (TypeError,json.JSONDecodeError): parsed={}
    usage=payload.get('usage',{})
    return parsed,latency,int(usage.get('prompt_tokens',len(prompt)//4)),int(usage.get('completion_tokens',len(content)//4))


def _score(pred: Any, truth: Any, qid: str) -> bool:
    """A malformed answer scores false; it never stops the run."""
    try: return _score_raw(pred, truth, qid)
    except (TypeError, ValueError, AttributeError, KeyError): return False


def _score_raw(pred: Any, truth: Any, qid: str) -> bool:
    if isinstance(truth,bool): return pred is truth
    if truth is None: return pred is None
    if qid.startswith('nearest_'):
        if not isinstance(pred,dict) or not isinstance(truth,dict): return False
        direction=pred.get('direction'); expected=truth.get('direction')
        dirs=('N','NE','E','SE','S','SW','W','NW')
        if direction and expected:
            a,b=dirs.index(str(direction).upper()),dirs.index(str(expected).upper())
            if min((a-b)%8,(b-a)%8)>1:return False
        try: dist=float(pred['distance']); actual=float(truth['distance'])
        except (KeyError,TypeError,ValueError): return False
        return abs(dist-actual)<=max(2,actual*.2)
    if qid=='ground_extremes' and isinstance(pred,dict) and isinstance(truth,dict):
        return all(pred.get(k) is not None and abs(float(pred[k])-float(truth[k]))<=1 for k in ('highest','lowest'))
    if qid=='forward_drop':
        try:return abs(float(pred)-float(truth))<=1
        except (TypeError,ValueError):return False
    return pred==truth


def evaluate(world_root: str|Path, positions: list[dict], names: list[str], base_url: str, model: str, key: str) -> dict:
    result={'model':model,'cases':[],'summary':{}}
    worlds={}
    for pos in positions:
        key_world=(pos['world'],pos['dimension'])
        if key_world not in worlds: worlds[key_world]=World(Path(world_root)/pos['world'],pos['dimension'])
        world=worlds[key_world]
        bank=questions(world,pos,float(pos.get('yaw',0)))
        for name in names:
            prompt,_=build_prompt(world,pos,name,bank)
            predicted,latency,prompt_tokens,completion_tokens=_request(prompt,model,key,base_url)
            scores={q['id']:_score(predicted.get(q['id']),q['answer'],q['id']) for q in bank}
            result['cases'].append({'position':pos['id'],'representation':name,'chars':len(prompt),
                'prompt_tokens':prompt_tokens,'completion_tokens':completion_tokens,'latency_ms':round(latency,2),
                'correct':sum(scores.values()),'total':len(scores),'score':round(sum(scores.values())/max(1,len(scores)),4),'answers':scores,
                'predicted':predicted})
    for name in names:
        cases=[c for c in result['cases'] if c['representation']==name]
        total=sum(c['total'] for c in cases); correct=sum(c['correct'] for c in cases)
        result['summary'][name]={'cases':len(cases),'accuracy':round(correct/max(1,total),4),
            'mean_chars':round(sum(c['chars'] for c in cases)/max(1,len(cases))),
            'mean_prompt_tokens':round(sum(c['prompt_tokens'] for c in cases)/max(1,len(cases))),
            'mean_completion_tokens':round(sum(c['completion_tokens'] for c in cases)/max(1,len(cases)),1),
            'mean_latency_ms':round(sum(c['latency_ms'] for c in cases)/max(1,len(cases)),2)}
    return result


def dry_run(world_root: str|Path, positions: list[dict], names: list[str], output: str|Path) -> None:
    worlds={}; lines=['# Radar dry-run prompts and examples','',f'Positions included: {len(positions)}; representations: {", ".join(names)}.','']
    for pos in positions:
        wk=(pos['world'],pos['dimension'])
        if wk not in worlds: worlds[wk]=World(Path(world_root)/pos['world'],pos['dimension'])
        world=worlds[wk]; bank=questions(world,pos,float(pos.get('yaw',0)))
        for name in names:
            prompt,_=build_prompt(world,pos,name,bank)
            lines += [f"## {pos['id']} — {name}",'',f'Prompt chars: {len(prompt)}','', '```text',prompt,'```','']
    Path(output).write_text('\n'.join(lines))


def main(argv: list[str]|None=None) -> int:
    parser=argparse.ArgumentParser(description='Benchmark compact Minecraft spatial representations')
    parser.add_argument('--worlds',default='worlds')
    parser.add_argument('--dry-run',action='store_true')
    parser.add_argument('--output',default='radar-results.json')
    parser.add_argument('--samples-output',default='RADAR-SAMPLES.md')
    parser.add_argument('--limit',type=int,default=0,help='limit number of positions (0 = all 60)')
    parser.add_argument('--representations',default=','.join(REPRESENTATIONS))
    args=parser.parse_args(argv)
    positions=load_positions()[:args.limit or None]
    if args.dry_run and not args.limit:
        positions=positions[:2]
    names=[n for n in args.representations.split(',') if n in REPRESENTATIONS]
    if not names: parser.error('choose at least one known representation')
    if args.dry_run:
        dry_run(args.worlds,positions,names,args.samples_output)
        print(f'Wrote prompts and examples to {args.samples_output}')
        return 0
    base=os.environ.get('MINEBOT_LLM_BASE_URL'); model=os.environ.get('MINEBOT_LLM_MODEL'); key=os.environ.get('MINEBOT_LLM_API_KEY')
    if not all((base,model,key)): parser.error('set MINEBOT_LLM_BASE_URL, MINEBOT_LLM_MODEL, and MINEBOT_LLM_API_KEY')
    result=evaluate(args.worlds,positions,names,base,model,key)
    Path(args.output).write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(result['summary'],indent=2))
    return 0

if __name__=='__main__': raise SystemExit(main())
