"""Bounded job specifications, proposals and independent review decisions, and the node's shape of them."""

from __future__ import annotations

import hashlib
import json
import math
import re
from typing import Any

from poolhouse.reputation.economy import assessment

DIGEST = re.compile(r'^[0-9a-f]{64}$')
JOB_ID = re.compile(r'^(job:[0-9a-f]{32}|job-[0-9]+|[a-z0-9][a-z0-9._-]*:[0-9a-f]{32}:[0-9]+)$')
SPEC_FIELDS = frozenset({'title', 'description', 'acceptance', 'deps', 'capabilities', 'limits', 'source_key', 'assignees', 'reviewers', 'project',
                         'origin'})
BOARD_FIELDS = SPEC_FIELDS - {'project'}
TIMES = frozenset({'at', 'created_at', 'started_at', 'blocked_at', 'heartbeat_at', 'deadline', 'reviewed_at', 'updated_at', 'as_of'})


def fingerprint(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def text(value: Any, name: str, maximum: int, *, optional: bool = False) -> str:
    if type(value) is not str or len(value) > maximum or (not optional and not value.strip()):
        raise ValueError(f'{name} must be nonempty text of at most {maximum} characters')
    return value


def words(value: Any, name: str, maximum: int = 32) -> list[str]:
    if type(value) is not list or len(value) > maximum:
        raise ValueError(f'{name} must be a list with at most {maximum} entries')
    result = [text(item, name, 500) for item in value]
    if len(set(result)) != len(result):
        raise ValueError(f'{name} cannot contain duplicates')
    return result


def job_spec(value: Any) -> dict[str, Any]:
    if type(value) is not dict or set(value) - SPEC_FIELDS:
        raise ValueError('job specification has unsupported fields')
    project = value.get('project', {})
    if type(project) is not dict or len(project) > 8:
        raise ValueError('project must be bounded permission metadata')
    project = {text(key, 'project key', 100): text(item, 'project value', 2000)
               for key, item in project.items()}
    acceptance = words(value.get('acceptance'), 'acceptance')
    if not acceptance:
        raise ValueError('at least one acceptance criterion is required')
    deps = words(value.get('deps', []), 'deps')
    if any(not JOB_ID.fullmatch(dep) for dep in deps):
        raise ValueError('dependencies must be job IDs')
    limits = value.get('limits', {})
    if type(limits) is not dict or set(limits) - {'model', 'max_wall_s', 'max_retries'}:
        raise ValueError('unsupported job limits')
    wall = limits.get('max_wall_s')
    if wall is not None and (type(wall) not in (int, float) or not math.isfinite(wall) or wall <= 0):
        raise ValueError('max_wall_s must be None or a positive finite number')
    retries = limits.get('max_retries')
    if 'max_retries' in limits and (type(retries) is not int or not 0 <= retries <= 10):
        raise ValueError('max_retries must be between 0 and 10')
    if 'model' in limits:
        text(limits['model'], 'model', 1024)
    origin = value.get('origin', 'outside')
    if origin not in ('own', 'outside'):
        raise ValueError('origin is own or outside')
    return {'title': text(value.get('title'), 'title', 200),
            'description': text(value.get('description', ''), 'description', 20000, optional=True),
            'acceptance': acceptance, 'deps': deps, 'project': project,
            'assignees': words(value.get('assignees', []), 'assignees'),
            'reviewers': words(value.get('reviewers', []), 'reviewers'),
            'capabilities': words(value.get('capabilities', []), 'capabilities'), 'limits': limits,
            'source_key': text(value.get('source_key', ''), 'source_key', 500, optional=True), 'origin': origin}


def checks(value: Any) -> list[dict[str, Any]]:
    if type(value) is not list or not 1 <= len(value) <= 32:
        raise ValueError('checks must contain one to 32 recorded results')
    result = []
    for item in value:
        if type(item) is not dict or set(item) != {'name', 'passed'} or type(item['passed']) is not bool:
            raise ValueError('a check requires a name and a boolean passed result')
        result.append({'name': text(item['name'], 'check name', 500), 'passed': item['passed']})
    if len({item['name'] for item in result}) != len(result):
        raise ValueError('check names cannot repeat')
    return result


def usage(value: Any) -> dict[str, Any]:
    if type(value) is not dict or set(value) - {'source', 'tokens_in', 'tokens_out', 'wall_seconds'}:
        raise ValueError('unsupported usage fields')
    result = {}
    for name, item in value.items():
        if name == 'source':
            result[name] = text(item, name, 200)
        elif type(item) not in (int, float) or not math.isfinite(item) or not 0 <= item <= 1e12:
            raise ValueError('usage counters must be finite and nonnegative')
        elif name != 'wall_seconds' and type(item) is not int:
            raise ValueError('token counts must be integers')
        else:
            result[name] = item
    return result


def submission(value: Any) -> dict[str, Any]:
    allowed = {'artifacts', 'checks', 'usage', 'summary', 'provenance'}
    if type(value) is not dict or set(value) - allowed:
        raise ValueError('unsupported submission fields')
    artifacts = value.get('artifacts')
    if type(artifacts) is not dict or not 1 <= len(artifacts) <= 32:
        raise ValueError('one to 32 artifact hashes are required')
    for name, digest in artifacts.items():
        text(name, 'artifact name', 500)
        if type(digest) is not str or not DIGEST.fullmatch(digest):
            raise ValueError('artifacts require SHA256 hashes')
    provenance = value.get('provenance', {})
    if type(provenance) is not dict or set(provenance) - {'commit', 'environment', 'model', 'runtime'}:
        raise ValueError('unsupported execution provenance')
    return {'artifacts': dict(artifacts), 'checks': checks(value.get('checks')),
            'usage': usage(value.get('usage', {})),
            'summary': text(value.get('summary', ''), 'summary', 2000, optional=True),
            'provenance': {key: text(item, key, 1024) for key, item in provenance.items()}}


def review_decision(value: Any, acceptance: list[str], artifacts: dict[str, str]) -> dict[str, Any]:
    allowed = {'accepted', 'reason', 'checks', 'outcome', 'verified_usage', 'quality', 'review'}
    if type(value) is not dict or set(value) - allowed or type(value.get('accepted')) is not bool:
        raise ValueError('review requires a boolean accepted decision')
    outcome = value.get('outcome', 'accepted' if value['accepted'] else 'rejected')
    if outcome not in ('accepted', 'rejected', 'blocked_infrastructure') or (outcome == 'accepted') != value['accepted']:
        raise ValueError('review outcome must agree with accepted')
    verified = checks(value.get('checks'))
    passed = {item['name'] for item in verified if item['passed']}
    if value['accepted'] and (not all(item['passed'] for item in verified) or not set(acceptance) <= passed):
        raise ValueError('acceptance requires independent passing checks for every criterion')
    result = {'accepted': value['accepted'], 'outcome': outcome,
              'reason': text(value.get('reason'), 'review reason', 2000), 'checks': verified}
    if 'verified_usage' in value:
        result['verified_usage'] = value['verified_usage']
    assessment({'checks': verified, 'artifacts': artifacts,
                **{key: value[key] for key in ('quality', 'review') if key in value},
                **({'usage': value['verified_usage']} if 'verified_usage' in value else {})})
    for name in ('quality', 'review'):
        if name in value:
            result[name] = value[name]
    return result


def wire_usage(value: dict[str, Any]) -> dict[str, Any]:
    """``value`` with its wall seconds as whole milliseconds, since a board entry holds no fractions."""
    out = {k: v for k, v in value.items() if k != 'wall_seconds'}
    if value.get('wall_seconds') is not None:
        out['wall_ms'] = round(value['wall_seconds'] * 1000)
    return out


def wire_spec(spec: dict[str, Any]) -> dict[str, Any]:
    """A validated specification as the node takes it: an unset wall limit left out, a set one in whole seconds."""
    if spec['project']:
        raise ValueError('a job belongs to the board it is made on; it names no project')
    limits = {k: v for k, v in spec['limits'].items() if v is not None}
    if 'max_wall_s' in limits:
        limits['max_wall_s'] = math.ceil(limits['max_wall_s'])
    return {**{k: v for k, v in spec.items() if k != 'project'}, 'limits': limits}


def seconds(value: Any) -> Any:
    """What the node answered with its times in seconds and its wall times as seconds, for readers that count in seconds."""
    if isinstance(value, list):
        return [seconds(item) for item in value]
    if not isinstance(value, dict):
        return value
    out = {}
    for key, item in value.items():
        if key in TIMES and type(item) is int:
            out[key] = item / 1000
        elif key == 'wall_ms':
            out['wall_seconds'] = item / 1000
        else:
            out[key] = seconds(item)
    return out
