"""Bounded immutable HIST DAG validation and conservative three-way planning.

This module never executes SQL, changes a branch, or starts jobs. Its result is
untrusted plan data which still requires native object/privilege/constraint
validation. Equal values are not proof that two business operations are equal.
"""
from __future__ import annotations
from dataclasses import dataclass
import hashlib
import json
import re
from typing import Any

UUID = re.compile(r'^[0-9a-f]{32}$')
MISSING = object()


class GraphError(ValueError):
    def __init__(self, code: int, message: str):
        self.code = code
        super().__init__(f'{code}: {message}')


def canonical(document: Any) -> bytes:
    pending=[(document,0)]; count=0
    while pending:
        value,depth=pending.pop();count+=1
        if depth>64 or count>1_000_000:raise GraphError(620065,'immutable JSON shape budget exceeded')
        if isinstance(value,dict):
            if any(not isinstance(key,str) for key in value):raise GraphError(620060,'JSON object keys must be strings')
            pending.extend((child,depth+1) for child in value.values())
        elif isinstance(value,list):pending.extend((child,depth+1) for child in value)
        elif not isinstance(value,(str,int,float,bool,type(None))):raise GraphError(620060,'non-JSON value type')
    try:
        return json.dumps(document,sort_keys=True,separators=(',',':'),ensure_ascii=False,
                          allow_nan=False).encode('utf-8',errors='strict')
    except (ValueError,UnicodeError,TypeError,RecursionError) as error:
        raise GraphError(620060,'invalid immutable JSON document') from error


def digest(document: Any) -> str:
    return hashlib.sha256(canonical(document)).hexdigest()


@dataclass(frozen=True)
class Revision:
    revision: str
    lineage: str
    parents: tuple[str,...]
    payload: bytes
    content_hash: str


class Graph:
    def __init__(self, *, node_limit: int = 100_000, byte_limit: int = 64*1024*1024):
        self._nodes: dict[str,Revision] = {}
        self._operation_hashes: dict[tuple[str,str,str],str] = {}
        self._bytes=0
        self.node_limit=node_limit
        self.byte_limit=byte_limit

    def add(self, document: dict, expected_hash: str) -> bool:
        """Import in parent-first order; identical retries return False."""
        if not isinstance(document,dict): raise GraphError(620060,'revision must be an object')
        identity=document.get('revision'); lineage=document.get('lineage'); parents=document.get('parents')
        if not isinstance(identity,str) or not UUID.fullmatch(identity) or not isinstance(lineage,str) or not UUID.fullmatch(lineage):
            raise GraphError(620060,'revision/lineage UUID is invalid')
        if not isinstance(parents,list) or len(parents)>2 or any(not isinstance(p,str) or not UUID.fullmatch(p) for p in parents):
            raise GraphError(620060,'parent identities are invalid')
        if len(set(parents))!=len(parents):raise GraphError(620060,'duplicate parent identity')
        payload=canonical(document); actual=hashlib.sha256(payload).hexdigest()
        if not isinstance(expected_hash,str) or actual!=expected_hash:
            raise GraphError(620060,'immutable revision digest differs')
        existing=self._nodes.get(identity)
        if existing:
            if existing.content_hash!=actual: raise GraphError(620061,'revision identity was reused with different content')
            return False
        if len(self._nodes)>=self.node_limit or self._bytes+len(payload)>self.byte_limit:
            raise GraphError(620065,'revision graph import budget exceeded')
        for parent in parents:
            if parent==identity: raise GraphError(620062,'revision cannot parent itself')
            if parent not in self._nodes: raise GraphError(620062,'required parent is absent or pruned')
            if self._nodes[parent].lineage!=lineage: raise GraphError(620063,'parent belongs to a different lineage')
        pending={}
        operations=document.get('operations',[])
        if not isinstance(operations,list) or len(operations)>100_000:
            raise GraphError(620060,'operation list is invalid')
        for operation in operations:
            if not isinstance(operation,dict): raise GraphError(620060,'operation must be an object')
            op_id=operation.get('operation_id'); scope=operation.get('request_scope')
            if op_id is None and scope is None: continue
            if not isinstance(op_id,str) or not UUID.fullmatch(op_id) or not isinstance(scope,str) or not scope or len(scope)>255:
                raise GraphError(620060,'operation deduplication scope is invalid')
            key=(lineage,scope,op_id); op_hash=digest(operation)
            previous=pending.get(key,self._operation_hashes.get(key))
            if previous is not None and previous!=op_hash:
                raise GraphError(620061,'operation/request identity was reused with different content')
            pending[key]=op_hash
        self._nodes[identity]=Revision(identity,lineage,tuple(parents),payload,actual)
        self._operation_hashes.update(pending); self._bytes+=len(payload)
        return True

    def document(self, revision: str) -> dict:
        try: return json.loads(self._nodes[revision].payload)
        except KeyError as error: raise GraphError(620062,'revision is absent or pruned') from error

    def ancestors(self, revision: str) -> set[str]:
        if revision not in self._nodes: raise GraphError(620062,'revision is absent or pruned')
        seen=set(); pending=[revision]
        while pending:
            value=pending.pop()
            if value in seen: continue
            seen.add(value); pending.extend(self._nodes[value].parents)
        return seen

    def merge_base(self, target: str, source: str) -> str:
        target_ancestors=self.ancestors(target); source_ancestors=self.ancestors(source)
        if self._nodes[target].lineage!=self._nodes[source].lineage:
            raise GraphError(620063,'histories have different lineages; bootstrap is explicit')
        common=target_ancestors & source_ancestors
        if not common: raise GraphError(620063,'no proven common ancestor')
        # A best common ancestor is not an ancestor of another common node.
        covered=set(); pending=[parent for value in common for parent in self._nodes[value].parents]
        while pending:
            value=pending.pop()
            if value in covered:continue
            covered.add(value);pending.extend(self._nodes[value].parents)
        best=common-covered
        if len(best)!=1: raise GraphError(620064,'multiple merge bases require explicit reconciliation')
        return next(iter(best))


def same(left: Any,right: Any) -> bool:
    if left is MISSING or right is MISSING: return left is right
    return canonical(left)==canonical(right)


def merge_row(base: dict|None, target: dict|None, source: dict|None, *,
              target_operations: tuple[str,...] = (), source_operations: tuple[str,...] = ()) -> dict:
    """Produce a proposal or explicit conflicts, never a winning-write guess."""
    if not all(value is None or isinstance(value,dict) for value in (base,target,source)):
        raise GraphError(620060,'row image must be an object or null')
    if same(source,base): return {'value':target,'conflicts':[],'source_changes_proposed':False}
    if same(target,base): return {'value':source,'conflicts':[],'source_changes_proposed':True}
    identical_operation=bool(target_operations) and set(target_operations)==set(source_operations)
    if same(target,source):
        if identical_operation: return {'value':target,'conflicts':[],'source_changes_proposed':False,'deduplicated':True}
        return {'value':target,'conflicts':[{'code':'semantic_same_value','message':'different or unproven operations reached the same value'}],'source_changes_proposed':False}
    if target is None or source is None or base is None:
        return {'value':target,'conflicts':[{'code':'row_lifecycle_conflict'}],'source_changes_proposed':False}
    result=dict(target); conflicts=[]
    for field in sorted(set(base)|set(target)|set(source)):
        before=base.get(field,MISSING); local=target.get(field,MISSING); remote=source.get(field,MISSING)
        if same(remote,before): continue
        if same(local,before):
            if remote is MISSING: result.pop(field,None)
            else: result[field]=remote
        elif same(local,remote) and identical_operation:
            continue
        else:
            conflicts.append({'field':field,'code':'semantic_same_value' if same(local,remote) else 'field_conflict'})
    return {'value':result,'conflicts':conflicts,'source_changes_proposed':not conflicts}
