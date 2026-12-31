"""Owned, revisioned execution snapshots. Stdlib, Unix advisory locks.

Only cooperating writers are serialized. The integrity hash detects accidental
edits; filesystem owners can fabricate metadata and are not authenticated here.
"""
import contextlib
import datetime
import errno
import fcntl
import hashlib
import importlib.util
import json
import math
import os
import re
from pathlib import Path
import shlex
import stat
import subprocess
import uuid

VERSION = 2
MAX_BYTES = 8 * 1024 * 1024
# Admission threshold; the hard history bound is MAX_BYTES. Active completion
# and re-verification remain possible here, rather than stranding reserved work.
MAX_RECEIPTS = 256
EXITS = {'ok':0, 'no_active_plan':0, 'budget_exhausted':2, 'state_error':3,
         'conflict':4, 'strategy_review_due':5}
DISPOSITIONS = ('working', 'repairing', 'waiting_external', 'awaiting_owner_decision',
                'handoff', 'complete')
# The id handoff-envelope.py new-id mints; a handoff blocker may record it.
HANDOFF_ID = re.compile(r'h-[0-9a-f]{20}')
PHASES = ('preflight', 'task', 'gate', 'blocked', 'handoff', 'closeout')
# What a lost snapshot took with it and no recovery can bring back.
RECOVERY_MISSING = ['receipts', 'verifications', 'revision_continuity', 'unlisted_gate_accounts']
# While a recovered history is unresolved, every other operation is refused.
RECOVERY_ALLOWED = ('record-verification', 'strategy-review', 'set-blocker', 'authorize',
                    'resolve-recovery')


class StateError(Exception):
    def __init__(self, message, status='state_error'):
        super().__init__(message)
        self.status = status


def need(condition, message, status='state_error'):
    if not condition:
        raise StateError(message, status)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                                    ensure_ascii=True).encode()).hexdigest()


def integer(value, minimum=0):
    return type(value) is int and value >= minimum


def text_field(value):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 8192


# Each operation's payload: (required, optional) top-level fields. The validators below
# and plan-state.py's --help and examples read this one table, so they cannot disagree.
PAYLOAD_FIELDS = {
    'init': (('plan','source','scope'), ('budget','stage','task','task_desc')),
    'show': ((), ()),
    'transition': (('phase',), ('stage','task','task_desc','gate','qualification')),
    'begin-round': (('gate_id',), ()),
    'record-verification': (('gate_id','repair_revision','evidence','checks'), ()),
    'complete-round': (('gate_id',), ()),
    'authorize': (('source','scope'), ('budget',)),
    'set-blocker': (('disposition','prevented_operation','evidence','dependency','remaining_work'),
                    ('owner_source','cancelled','reason','handoff_id')),
    'strategy-review': (('gate_id','checkpoint','observations','assessment','alternatives'), ()),
    'migrate': (('source','scope'), ('legacy_evidence','legacy_blocker')),
    'finish': (('evidence',), ()),
    'recover': (('run_id','plan','source','scope','gate','rounds','round_evidence','last_known',
                 'known_operation_ids','source_evidence','budget_source','gate_accounts'),
                ('reservation_source','stage','task','task_desc','remaining_work')),
    'resolve-recovery': (('source','scope','evidence'), ()),
    'release': ((), ()),
}


def names(values, limit=12):
    """A bounded, comma-separated list of caller-supplied names for a refusal message."""
    shown = [str(v)[:64] for v in values[:limit]]
    return ', '.join(shown) + (f' (+{len(values)-limit} more)' if len(values) > limit else '')


def fields(payload, required, optional=()):
    need(isinstance(payload, dict), 'payload must be an object')
    missing = [f for f in required if f not in payload]
    unknown = sorted(f for f in payload if f not in required and f not in optional)
    parts = (['missing payload fields: '+names(missing)] if missing else []) + \
            ([('unknown: ' if missing else 'unknown payload fields: ')+names(unknown)] if unknown else [])
    need(not parts, '; '.join(parts))


def operation_fields(payload, operation):
    fields(payload, *PAYLOAD_FIELDS[operation])


def filled(payload):
    """Refuse an example pasted as printed. For new payloads only: a run an older version
    saved with one stays readable."""
    blank=[k for k in (payload if isinstance(payload,dict) else ()) if isinstance(payload[k],str) and re.fullmatch(r'\s*<[^<>]*>\s*',payload[k])]
    need(not blank, 'fill in '+names(blank)+': a printed example is no evidence and no owner request')


def gate_valid(gate):
    need(isinstance(gate, dict) and set(gate) == {'id','repair_revision','checks'}, 'invalid gate')
    need(text_field(gate['id']) and text_field(gate['repair_revision']), 'gate identity required')
    checks = gate['checks']
    need(isinstance(checks,list) and checks and all(text_field(c) for c in checks)
         and len(checks) == len(set(checks)), 'nonempty unique declared checks required')


def verification_valid(gate, receipt):
    operation_fields(receipt,'record-verification')
    need(receipt['gate_id']==gate['id'] and receipt['repair_revision']==gate['repair_revision'],
         'verification belongs to another gate or repair revision','conflict')
    checks=receipt['checks'];problems=[]
    if not text_field(receipt['evidence']):
        problems.append('evidence is empty')
    if not isinstance(checks,dict):
        problems.append('checks must map each declared check to passed or failed')
    else:
        missing=[c for c in gate['checks'] if c not in checks]
        extra=sorted(c for c in checks if c not in gate['checks'])
        misread=[c for c,v in checks.items() if not isinstance(v,str) or v not in ('passed','failed')]
        if missing:
            problems.append('missing declared checks: '+names(missing))
        if extra:
            problems.append('undeclared checks: '+names(extra))
        if misread:
            problems.append('not passed or failed: '+names(misread))
    need(not problems,'verification needs original evidence and exact declared check coverage: '
         +'; '.join(problems))


def blocker_valid(state):
    disposition=state['disposition'];blocker=state['blocker'];phase=state['phase']
    if disposition in ('working','repairing'):
        need(blocker is None and phase not in ('blocked','handoff'),
             'runnable disposition contradicts blocker or phase')
        return
    if disposition=='complete':
        fields(blocker,('closeout_evidence',))
        need(text_field(blocker['closeout_evidence']) and phase=='closeout',
             'terminal state requires close-out evidence')
        return
    fields(blocker,('disposition','prevented_operation','evidence','dependency',
                    'remaining_work','cancel_authorization_id'),('owner_source','cancelled','reason','handoff_id'))
    need(blocker['disposition']==disposition and
         phase==('handoff' if disposition=='handoff' else 'blocked'),
         'blocker disposition or phase mismatch')
    need(all(text_field(blocker[k]) for k in ('prevented_operation','evidence','dependency')),
         'blocker metadata requires original evidence and dependency')
    remaining=blocker['remaining_work']
    need(isinstance(remaining,list) and len(remaining)<=64 and all(text_field(v) for v in remaining),
         'invalid remaining work')
    cancelled=blocker.get('cancelled',False)
    need(type(cancelled) is bool,'invalid cancellation flag')
    if cancelled:
        identity=blocker['cancel_authorization_id']
        need(disposition=='awaiting_owner_decision' and text_field(blocker.get('owner_source'))
             and isinstance(identity,str) and len(identity)==64 and
             all(c in '0123456789abcdef' for c in identity),'invalid cancellation authority')
    else:
        need(blocker['cancel_authorization_id'] is None,'unexpected cancellation authority')
    if disposition=='handoff':
        need(text_field(blocker.get('reason')),'handoff requires original measured reason')
    handoff_id_valid(disposition,blocker)


def handoff_id_valid(disposition,blocker):
    # Optional, so a snapshot written before the field existed stays valid.
    if 'handoff_id' in blocker:
        need(disposition=='handoff' and isinstance(blocker['handoff_id'],str)
             and HANDOFF_ID.fullmatch(blocker['handoff_id']) is not None,
             'handoff_id must be a minted id (h- and 20 hex) on a handoff')


def is_sha256(value):
    return isinstance(value,str) and len(value)==64 and all(c in '0123456789abcdef' for c in value)


def citation_valid(citation,evidence_count):
    """A claim's source: where in which cited file. It ties the claim to a hashed file."""
    fields(citation,('evidence','at'))
    need(integer(citation['evidence']) and citation['evidence']<evidence_count
         and text_field(citation['at']),'a recovered claim must cite its source evidence')


def round_evidence_valid(rows,completed,evidence_count):
    # Length first: `completed` is caller input and may be any size.
    need(isinstance(rows,list) and len(rows)==completed
         and [r.get('round') if isinstance(r,dict) else None for r in rows]==list(range(1,completed+1)),
         'every spent round, and only those, needs evidence')
    for row in rows:
        fields(row,('round','verdict','source'))
        need(row['verdict'] in ('passed','failed','unknown'),'round evidence needs a verdict or unknown')
        citation_valid(row['source'],evidence_count)


def known_ids_valid(ids):
    need(isinstance(ids,list) and 1<=len(ids)<=MAX_RECEIPTS and all(text_field(v) for v in ids),
         'recovery must name the operation ids known to have run')


def recovery_valid(state):
    record=state['recovery']
    fields(record,('source_evidence','last_known','known_operation_ids','round_evidence',
                   'budget_source','reservation_source','account_sources','missing_history',
                   'recovered_under','resolution'))
    need(record['missing_history']==RECOVERY_MISSING,'recovery must name its missing history')
    need(text_field(record['recovered_under']),'recovery must keep the source it was made under')
    evidence=record['source_evidence']
    need(isinstance(evidence,list) and evidence,'recovery needs source evidence')
    for item in evidence:
        fields(item,('path','sha256'))
        need(text_field(item['path']) and is_sha256(item['sha256']),'invalid source evidence')
    last=record['last_known']
    fields(last,('revision','operation','source'))
    need(integer(last['revision'],1) and text_field(last['operation']),'invalid last known point')
    citation_valid(last['source'],len(evidence))
    known_ids_valid(record['known_operation_ids'])
    round_evidence_valid(record['round_evidence'],len(record['round_evidence']),len(evidence))
    citation_valid(record['budget_source'],len(evidence))
    if record['reservation_source'] is not None:
        citation_valid(record['reservation_source'],len(evidence))
    sources=record['account_sources']
    need(isinstance(sources,dict),'invalid saved account sources')
    for citation in sources.values():
        citation_valid(citation,len(evidence))
    resolution=record['resolution']
    if resolution is None:
        need(state['disposition'] in ('waiting_external','awaiting_owner_decision','handoff')
             and state['qualification']=='blocked','unresolved recovery must stay blocked')
    else:
        fields(resolution,('source','evidence'))
        need(text_field(resolution['source']) and text_field(resolution['evidence']),
             'invalid recovery resolution')


def validate(state):
    need(isinstance(state,dict) and state.get('schema_version') == VERSION, 'unsupported schema; migrate legacy explicitly')
    required={'schema_version','run_id','revision','owner','plan','phase','stage','task','task_desc',
              'updated','gate','rounds','gate_accounts','authorization','disposition',
              'qualification','blocker','strategy','receipts','integrity',
              'remediation_round','remediation_budget'}
    # `recovery` is optional, so a snapshot written before the field existed stays valid.
    need(set(state)-{'recovery'}==required, 'invalid snapshot fields')
    need(state['integrity']==digest({k:v for k,v in state.items() if k!='integrity'}), 'snapshot integrity mismatch')
    need(integer(state['revision'],1) and str(uuid.UUID(state['run_id']))==state['run_id'], 'invalid run/revision')
    need(isinstance(state['owner'],dict) and set(state['owner'])=={'root','common','git_dir','branch'}, 'invalid owner')
    need(all(text_field(v) for v in state['owner'].values()), 'owner identity required')
    need(text_field(state['plan']) and state['phase'] in PHASES and state['disposition'] in DISPOSITIONS, 'invalid projection')
    need(state['qualification'] in ('pending','pass','no_go','blocked'), 'invalid qualification')
    blocker_valid(state)
    if 'recovery' in state:
        recovery_valid(state)
    need(integer(state['stage']) and isinstance(state['task'],str) and isinstance(state['task_desc'],str), 'invalid task projection')
    stamp=datetime.datetime.fromisoformat(state['updated'].replace('Z','+00:00'))
    need(stamp.tzinfo is not None, 'UTC timestamp required')
    rounds=state['rounds']
    need(isinstance(rounds,dict) and set(rounds)=={'completed','budget','active'}, 'invalid round account')
    need(integer(rounds['completed']) and integer(rounds['budget'],1), 'invalid round counts')
    active=rounds['active']
    need(active is None or isinstance(active,dict), 'invalid active round')
    need(rounds['completed']+(active is not None)<=rounds['budget'], 'reserved work exceeds authority')
    need(state['remediation_round']==rounds['completed']+(active is not None)
         and state['remediation_budget']==rounds['budget'], 'projection disagrees with account')
    need(isinstance(state['receipts'],dict), 'invalid receipt history')
    need(isinstance(state['gate_accounts'],dict), 'invalid prior gate accounts')
    auth=state['authorization']
    need(isinstance(auth,dict) and set(auth)=={'source','scope','id'}, 'invalid authority')
    need(text_field(auth['source']) and text_field(auth['scope']) and auth['id']==digest({'source':auth['source'],'scope':auth['scope']}), 'authority identity mismatch')
    if state['strategy'] is not None:
        if isinstance(state['strategy'],dict) and set(state['strategy'])=={'migration_evidence'}:
            ev=state['strategy']['migration_evidence']
            need(isinstance(ev,dict) and text_field(ev.get('source')) and ev.get('disposition')=='completed',
                 'invalid original migration evidence')
            gate_valid(ev.get('gate'));verification_valid(ev['gate'],ev.get('verification'))
        else:
            strategy_valid(state['strategy'])
    if state['gate'] is not None:
        gate_valid(state['gate'])
    if active is not None:
        need(set(active) in ({'number','authorization_id','verification'},
                            {'number','authorization_id','verification','migration_source'},
                            {'number','authorization_id','verification','recovery_source'}), 'invalid active-round fields')
        need(state['gate'] is not None and active['number']==rounds['completed']+1
             and isinstance(active['authorization_id'],str) and len(active['authorization_id'])==64,
             'invalid active-round identity')
        if active['verification'] is not None:
            verification=active['verification']
            need(isinstance(verification,dict) and isinstance(verification.get('worktree_digest'),str)
                 and len(verification['worktree_digest'])==64, 'invalid repair fingerprint')
            verification_valid(state['gate'],{k:v for k,v in verification.items() if k!='worktree_digest'})
    for gate_id,account in state['gate_accounts'].items():
        need(text_field(gate_id) and isinstance(account,dict)
             and set(account)=={'completed','budget','active'} and account['active'] is None
             and integer(account['completed']) and integer(account['budget'],1)
             and account['completed']<=account['budget'], 'invalid saved gate account')
        need(account['completed']<=rounds['budget'] and account['budget']<=rounds['budget'],
             'saved gate account exceeds current scoped ceiling')
    for operation_id,row in state['receipts'].items():
        need(text_field(operation_id) and isinstance(row,dict) and set(row)=={'request','receipt'}
             and isinstance(row['request'],str) and len(row['request'])==64, 'invalid receipt record')
        receipt=row['receipt']
        need(isinstance(receipt,dict) and receipt.get('status')=='ok'
             and receipt.get('operation_id')==operation_id and receipt.get('run_id')==state['run_id']
             and integer(receipt.get('revision'),1) and receipt['revision']<=state['revision']
             and text_field(receipt.get('operation')), 'invalid receipt identity')
    return state


def owner_of(repo):
    def git(*args):
        p=subprocess.run(['git','-C',str(repo),*args],capture_output=True,text=True,timeout=10)
        need(p.returncode==0, 'git worktree identity unavailable')
        return p.stdout.strip()
    top=subprocess.run(['git','-C',str(repo),'rev-parse','--show-toplevel'],capture_output=True,text=True,timeout=10)
    need(top.returncode==0, f'no run in this folder: {repo} ('+(top.stderr.strip().splitlines() or ['git gave no reason'])[0]+')')
    root=Path(top.stdout.strip()).resolve()
    need(root.stat().st_uid==os.getuid() and not root.stat().st_mode & 0o002, 'unsafe repo root')
    marker=root/'.git'
    need(not marker.is_symlink(), 'symlink git marker refused')
    common=Path(git('rev-parse','--path-format=absolute','--git-common-dir'))
    git_dir=Path(git('rev-parse','--absolute-git-dir'))
    need(not common.is_symlink() and not git_dir.is_symlink(), 'symlink git directory refused')
    common=common.resolve();git_dir=git_dir.resolve()
    registered=git('worktree','list','--porcelain','-z').split('\0')
    need('worktree '+str(root) in registered, 'git pointer is not a registered worktree')
    if marker.is_file():
        need(git_dir.parent==common/'worktrees', 'unregistered git-directory pointer')
        backlink=git_dir/'gitdir'
        need(not backlink.is_symlink() and Path(backlink.read_text().strip())==marker,
             'linked worktree backlink mismatch')
    else:
        need(marker.is_dir() and git_dir==marker and common==git_dir, 'invalid main worktree marker')
    need(common.stat().st_uid==os.getuid() and not common.stat().st_mode & 0o002, 'unsafe common directory')
    # A detached HEAD (a tag build, a rebase, a bisect) has no branch, so it owns no run:
    # `symbolic-ref -q` exits 1 there, and any other failure is still an identity error.
    # The full ref: `--short` answers `heads/x` for a branch that shares its name with a tag.
    head=subprocess.run(['git','-C',str(repo),'symbolic-ref','-q','HEAD'],
                        capture_output=True,text=True,timeout=10)
    need(head.returncode in (0,1), 'git worktree identity unavailable')
    return {'root':str(root),'common':str(common),'git_dir':str(git_dir),
            'branch':head.stdout.strip().removeprefix('refs/heads/') if head.returncode==0 else None}


@contextlib.contextmanager
def state_lock(directory):
    lock=os.open('plan-state.lock',os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,
                 0o600,dir_fd=directory)
    try:
        st=os.fstat(lock)
        need(stat.S_ISREG(st.st_mode) and st.st_uid==os.getuid() and st.st_nlink==1
             and stat.S_IMODE(st.st_mode)==0o600,
             'unsafe lock')
        fcntl.flock(lock,fcntl.LOCK_EX)
        yield
    finally:
        os.close(lock)


@contextlib.contextmanager
def own_directory(parent, name, create=False):
    """The folder's descriptor. An OS error under it leaves here naming its whole path."""
    parent_fd=os.open(parent,os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    fd=None
    try:
        if create:
            try:
                os.mkdir(name,mode=0o700,dir_fd=parent_fd)
                os.fsync(parent_fd)
            except FileExistsError:
                pass
        fd=os.open(name,os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,dir_fd=parent_fd)
        st=os.fstat(fd)
        need(st.st_uid==os.getuid() and not st.st_mode & 0o002, 'unsafe state directory')
        yield fd
    except OSError as e:
        if not (isinstance(e.filename,str) and os.path.isabs(e.filename)):
            e.filename=os.path.join(parent,name,'' if e.filename in (None,name) else str(e.filename))
        raise
    finally:
        if fd is not None:
            os.close(fd)
        os.close(parent_fd)


def read_raw(directory, name):
    """The bytes of a state file of ours, or None when there is none."""
    try:
        fd=os.open(name,os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,dir_fd=directory)
    except FileNotFoundError:
        return None
    with os.fdopen(fd,'rb') as f:
        st=os.fstat(f.fileno())
        # No name left: a writer replaced the file since the open, and this is the whole old one.
        need(stat.S_ISREG(st.st_mode) and st.st_uid==os.getuid() and st.st_nlink<=1
             and st.st_size<=MAX_BYTES and not st.st_mode & 0o002, 'unsafe snapshot or pointer')
        raw=f.read(MAX_BYTES+1)
        need(len(raw)<=MAX_BYTES, 'snapshot too large')
        return raw


def read_json(directory, name):
    raw=read_raw(directory,name)
    return None if raw is None else parsed(raw,name)


def parsed(raw,name):
    """The document in a state file's bytes; one cut short or edited is named, not cleared."""
    try:
        return json.loads(raw)
    except ValueError as e:
        where=('.claude/' if name=='plan-progress.json' else 'plan-state-runs/')+name
        raise StateError(f'{where} is damaged ({type(e).__name__}): no operation reads or clears it, so ask the owner') from e


def replace_json(directory,name,value):
    replace_raw(directory,name,(json.dumps(value,sort_keys=True,indent=2)+'\n').encode())


def replace_raw(directory,name,raw):
    need(len(raw)<=MAX_BYTES, 'snapshot exceeds size limit')
    temp='.plan-state-'+uuid.uuid4().hex
    fd=os.open(temp,os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,0o600,dir_fd=directory)
    try:
        with os.fdopen(fd,'wb') as f:
            f.write(raw);f.flush();os.fsync(f.fileno())
        os.replace(temp,name,src_dir_fd=directory,dst_dir_fd=directory)
        os.fsync(directory)
    finally:
        try:
            os.unlink(temp,dir_fd=directory)
        except FileNotFoundError:
            pass


def pointer_name(owner):
    return hashlib.sha256(owner['git_dir'].encode()).hexdigest()+'.json'


def stored_pointer(owner):
    """This worktree's pointer, whatever branch or folder it names, or None."""
    try:
        with own_directory(owner['common'], 'plan-state-runs') as fd:
            value=read_json(fd,pointer_name(owner))
    except FileNotFoundError:
        return None
    # It is found by the worktree's git directory, so another one there is damage.
    need(value is None or (isinstance(value,dict) and set(value)=={'owner','run_id'}
         and isinstance(value['owner'],dict) and value['owner'].get('git_dir')==owner['git_dir']
         and str(uuid.UUID(value['run_id']))==value['run_id']), 'invalid pointer')
    return value


def read_pointer(owner):
    value=stored_pointer(owner)
    if value is not None and not same_owner(value['owner'],owner):
        raise lost_run(owner,value)
    return value


ARCHIVE='plan-state-archive'
IDLE_SECONDS=24*60*60


def same_worktree(a,b):
    """The same worktree, whatever branch either names."""
    return isinstance(a,dict) and all(a.get(k)==b[k] for k in ('root','common','git_dir'))


def same_owner(saved,owner):
    """`heads/x` is how a version before 5.4.0 recorded branch x when a tag had its name."""
    return saved==owner or (same_worktree(saved,owner) and owner['branch'] is not None
                            and saved.get('branch')=='heads/'+owner['branch'])


def run_branch(owner,state):
    """The run's branch by the name git has for it now (same_owner)."""
    branch=state['owner']['branch']
    if branch.startswith('heads/') and not branch_exists(owner,branch):
        return branch.removeprefix('heads/')
    return branch


def worktree_run(owner,directory):
    """This worktree's validated v2 snapshot on any branch, or None. Its pointer, when
    present, must name this worktree and this run; anything else is left to read_owned."""
    state=read_json(directory,'plan-progress.json')
    if not (isinstance(state,dict) and state.get('schema_version')==VERSION):
        return None
    validate(state)
    if not same_worktree(state['owner'],owner):
        return None
    try:
        with own_directory(owner['common'],'plan-state-runs') as fd:
            pointer=read_json(fd,pointer_name(owner))
    except FileNotFoundError:
        pointer=None
    if pointer is not None and not (isinstance(pointer,dict) and set(pointer)=={'owner','run_id'}
                                    and same_worktree(pointer['owner'],owner)
                                    and pointer['run_id']==state['run_id']):
        return None
    return state


def finished_run(repo):
    """This worktree's `complete` snapshot on any branch, or None: what a hook stands aside
    for where `show`, on another branch than the run's, reports no active plan."""
    owner=owner_of(repo)
    try:
        with own_directory(owner['root'],'.claude') as directory:
            run=worktree_run(owner,directory)
    except FileNotFoundError:
        return None
    return run if run and run['disposition']=='complete' else None


def handoff_outcome(owner,handoff_id):
    """'HANDOFF_ACCEPTED' or 'HANDOFF_FAILED' when this root's claim for the id holds that
    outcome, else None. The claim outlives the envelopes, which a supervisor removes. An
    empty or partial one, or another id's, says only that the id is taken."""
    try:
        with own_directory(str(Path(owner['root'])/'.claude'),'handoffs') as fd:
            claim=read_json(fd,f'.{handoff_id}.claim')
    except (OSError,ValueError,RecursionError,StateError):
        return None
    if isinstance(claim,dict) and claim.get('handoff_id')==handoff_id \
            and claim.get('event') in ('HANDOFF_ACCEPTED','HANDOFF_FAILED'):
        return claim['event']
    return None


def holds_no_live_work(owner,state,payload=None):
    """Whether this `init` payload may archive this worktree's run and start over; with
    none, whether one for another plan, on a new owner request, may."""
    blocker=state['blocker'] or {}
    payload=payload if isinstance(payload,dict) else {}
    root=Path(owner['root'])
    same=text_field(payload.get('plan')) and (root/payload['plan']).resolve()==(root/state['plan']).resolve()
    if state['disposition']=='complete':
        return True
    if blocker.get('cancelled'):
        # A cancellation ends at the owner's next authorization, so the request it stopped
        # does not start the same plan again either.
        return (blocker['cancel_authorization_id']==state['authorization']['id']
                and not (same and digest({k:payload.get(k) for k in ('source','scope')})==state['authorization']['id']))
    if state['disposition']!='handoff' or 'handoff_id' not in blocker:
        return False
    outcome=handoff_outcome(owner,blocker['handoff_id'])
    # Nobody took a failed handoff's work. Another plan may start; the same one resumes.
    return outcome=='HANDOFF_ACCEPTED' or (outcome=='HANDOFF_FAILED' and not same)


def archived_run(owner,state):
    return str(Path(owner['root'])/'.claude'/ARCHIVE/(state['run_id']+'.json'))


def archive_run(owner,state):
    """Copy a snapshot that holds no live work to .claude/plan-state-archive/<run_id>.json, then drop its
    pointer. The caller then writes the new snapshot and its pointer, in that order. An
    interruption anywhere leaves either the old run or its archived copy, never a pointer
    with no snapshot."""
    with own_directory(str(Path(owner['root'])/'.claude'),ARCHIVE,True) as fd:
        replace_json(fd,state['run_id']+'.json',state)
    drop_pointer(owner)


def drop_pointer(owner):
    """Remove this worktree's pointer; one already gone is no error."""
    try:
        with own_directory(owner['common'],'plan-state-runs') as fd:
            os.unlink(pointer_name(owner),dir_fd=fd)
            os.fsync(fd)
    except FileNotFoundError:
        pass


def tidy_pointer(owner):
    """Drop a finished run's pointer. The run is over either way, so a git folder this
    session may not write (a sandbox) is no failure. The next call that writes here tries again,
    and `release` clears it from a new worktree of the same name. What the receipt says of it."""
    try:
        drop_pointer(owner)
    except OSError as e:
        return {'pointer':f'left in place ({failure(e)}): a new worktree of this name needs `release` first'}
    return {}


def detached(owner):
    """The refusal for a detached HEAD, naming the unfinished run a branch switch goes on with."""
    text='detached HEAD owns no run: '
    try:
        with own_directory(owner['root'],'.claude') as directory:
            state=worktree_run(owner,directory)
    except (OSError,StateError):
        state=None
    if state is None or state['disposition']=='complete':
        return StateError(text+'switch to a branch first')
    if not handoff_failed(owner,state) and holds_no_live_work(owner,state):
        return StateError(text+'switch to a branch first; '+run_facts(owner,state)+' and holds no live work')
    return StateError(text+'switch to a branch first. '+next_step(owner,state))


def handoff_failed(owner,state):
    return (state['disposition']=='handoff'
            and handoff_outcome(owner,state['blocker'].get('handoff_id'))=='HANDOFF_FAILED')


def run_command(owner,operation,payload=None,revision=None,git=None):
    """The one command a refusal names, ready to run from any folder. `git` runs first."""
    call=(f"python3 {shlex.quote(str(Path(__file__).resolve().with_name('plan-state.py')))} {operation} "
          f"--repo {shlex.quote(owner['root'])}")
    if payload is not None:
        call=(f"printf '%s\\n' {shlex.quote(json.dumps(payload))} | {call} --expected-revision {revision} "
              f"--operation-id {operation}-{uuid.uuid4().hex[:8]}")
    if git:
        call=' '.join(shlex.quote(w) for w in ('git','-C',owner['root'],*git))+' && '+call
    return call


def state_file(owner):
    return str(Path(owner['root'])/'.claude/plan-progress.json')


def pointer_file(owner):
    return str(Path(owner['common'])/'plan-state-runs'/pointer_name(owner))


def run_facts(owner,state):
    cancelled=(state['blocker'] or {}).get('cancelled')
    return '{} on branch {} is {} ({})'.format(state['plan'],run_branch(owner,state),
        state['disposition']+(', cancelled by the owner' if cancelled else ''),state_file(owner))


def lost_run(owner,pointer):
    """The refusal for a pointer whose state file is gone: nothing here names its plan."""
    return StateError(f"a run was started here on branch {pointer['owner'].get('branch')}, and its state file is "
        f"gone ({state_file(owner)}; pointer {pointer_file(owner)}), so its plan is not on record. If its work "
        "goes on, `recover` rebuilds it from that branch; if not, clear the pointer\nrun: "+run_command(owner,'release'),
        'state_error' if same_owner(pointer['owner'],owner) else 'conflict')


def next_step(owner,state):
    """What an unfinished run of this worktree is, and the one command that moves it on."""
    facts=run_facts(owner,state)
    blocker=state['blocker'] or {}
    failed=handoff_failed(owner,state)
    if not failed and holds_no_live_work(owner,state):
        return (facts+'. It holds no live work: `init` starts another plan over it, or this one on a new owner '
                'request\nrun: '+init_command(owner))
    waits=blocker.get('dependency')
    if waits:
        facts+='; it waits on: '+' '.join(waits.split())[:160]
    branch=run_branch(owner,state);git=None
    if not branch_exists(owner,branch):
        new=renamed_to(owner,state)
        there=new and new!=owner['branch'] and checked_out_at(owner,new)
        if there:
            return (f'{facts}, and that branch was renamed to {new}, which is checked out in the worktree {there}. '
                    'Switch that one to another branch, then ask again; this shows what runs there\nrun: '
                    +run_command({'root':there},'show'))
        if new:
            return (f'{facts}, and that branch was renamed to {new}. Give it back its name to go on or finish\nrun: '
                    +run_command(owner,'show',git=('branch','-m',new,branch)))
        if new is None:
            return f'{facts}, and that branch is gone\nrun: '+run_command(owner,'release')
        facts+=', and that branch is gone or renamed: git keeps no reflog here to tell which'
        git=('switch','-c',branch)
    elif branch!=owner['branch']:
        git=('switch',branch)
        there=checked_out_at(owner,branch)
        if there and not os.path.lexists(there):
            return (f'{facts}, and git still lists that branch in the worktree {there}, which is gone\nrun: '
                    +run_command(owner,'show',git=('worktree','prune')))
        if there:
            return (f'{facts}, and that branch is checked out in the worktree {there}. Switch that one to another '
                    'branch, then ask again; this shows what runs there\nrun: '+run_command({'root':there},'show'))
    record=state.get('recovery')
    if record is not None and record['resolution'] is None:
        return (facts+', and its recovered history waits for the owner\nrun: '
                +run_command(owner,'resolve-recovery',{'source':'<the owner review, quoted>',
                    'scope':state['authorization']['scope'],'evidence':'<what the owner reviewed>'},state['revision'],git))
    if state['disposition'] not in ('working','repairing'):
        return (facts+('. Its handoff failed, so nobody took its work: `init` starts another plan over it, and this '
                       'resumes it' if failed else '. If you were asked to go on with this plan and what it waits on is '
                       'settled, this resumes it; if its work is over, `finish` it instead')
                +'\nrun: '+run_command(owner,'set-blocker',{'disposition':'working','prevented_operation':'none',
                    'evidence':'<why its work goes on here>','dependency':'none','remaining_work':[]},state['revision'],git))
    active=state['rounds']['active']
    if active is not None:
        facts+=f", with repair round {active['number']} open"
        gate=state['gate']
        if not verified_now(state):
            return (facts+'. Record what its checks show now, then complete it\nrun: '
                    +run_command(owner,'record-verification',{'gate_id':gate['id'],'repair_revision':gate['repair_revision'],
                        'evidence':'<what ran, and its result>','checks':{c:'<passed or failed>' for c in gate['checks']}},
                        state['revision'],git))
        return facts+'\nrun: '+run_command(owner,'complete-round',{'gate_id':gate['id']},state['revision'],git)
    return (facts+'. Go on with it; only if its work is over, finish it, with the evidence filled in\nrun: '
            +run_command(owner,'finish',{'evidence':'<what shows its work is over>'},state['revision'],git))


def updated_at(state):
    return datetime.datetime.fromisoformat(state['updated'].replace('Z','+00:00')).timestamp()


def renamed_to(owner,state):
    """The branch the run's branch was renamed to since its last update, None when there is
    none, or False when git keeps no reflog to tell. A rename leaves the run's work under a
    name its snapshot does not hold, and the branch's own reflog moves with it. A rename made
    before that update was another branch of the same name."""
    kept=subprocess.run(['git','-C',owner['root'],'config','--type=bool','core.logAllRefUpdates'],
                        capture_output=True,text=True,timeout=10)
    if kept.stdout.strip()=='false':
        return False
    p=subprocess.run(['git','-C',owner['root'],'reflog','--all','--date=unix','--format=%gD %gs'],
                     capture_output=True,text=True,timeout=10)
    need(p.returncode==0,'git cannot say whether a branch was renamed')
    updated=int(updated_at(state))
    renames=[(int(at),now) for now,at in re.findall(
        r'^refs/heads/(\S+)@\{(\d+)\} Branch: renamed refs/heads/'+re.escape(run_branch(owner,state))+' to ',p.stdout,re.M)
        if int(at)>=updated]
    # `git branch -c` copies the reflog too, so the copy shows the same rename.
    copies=set(re.findall(r'^\S+@\{\d+\} Branch: copied refs/heads/\S+ to refs/heads/(\S+)$',p.stdout,re.M))
    return min((at,now in copies,now) for at,now in renames)[2] if renames else None


def verified_now(state):
    """Whether the open round holds a verification of the files as they are."""
    receipt=state['rounds']['active']['verification']
    try:
        return receipt is not None and receipt['worktree_digest']==worktree_digest(state['owner'])
    except (StateError,OSError,subprocess.SubprocessError):
        return False


def checked_out_at(owner,branch):
    """The worktree that has the branch checked out, or None."""
    p=subprocess.run(['git','-C',owner['root'],'worktree','list','--porcelain','-z'],
                     capture_output=True,text=True,timeout=10)
    for entry in p.stdout.split('\0\0') if p.returncode==0 else ():
        lines=entry.split('\0')
        if 'branch refs/heads/'+branch in lines:
            return lines[0].removeprefix('worktree ')
    return None


def branch_exists(owner,branch):
    if branch==owner['branch']:
        return True     # checked out; with no commit yet it has no ref
    p=subprocess.run(['git','-C',owner['root'],'show-ref','--verify','--quiet','refs/heads/'+branch],
                     capture_output=True,timeout=10)
    need(p.returncode in (0,1),'git cannot say whether branch '+branch+' exists')
    return p.returncode==0


def archive_raw(owner,name,raw):
    """Keep `raw` byte for byte under .claude/plan-state-archive/, never over another file."""
    folder=Path(owner['root'])/'.claude'
    with own_directory(str(folder),ARCHIVE,True) as fd:
        stem,suffix=name,0
        while True:
            try:
                os.stat(name,dir_fd=fd,follow_symlinks=False)
            except FileNotFoundError:
                break
            suffix+=1
            name=stem.removesuffix('.json')+f'.{suffix}.json'
        replace_raw(fd,name,raw)
    return str(folder/ARCHIVE/name)


def release(owner,directory):
    """Clear a leftover that holds no live work, keeping a copy: a pointer whose state file
    is gone, an unfinished run whose branch or folder is gone, a copy of another folder's run,
    or a legacy display file. The copy comes first and the state file goes last, so an interruption
    leaves what a second call clears."""
    raw=read_raw(directory,'plan-progress.json')
    state=None if raw is None else parsed(raw,'plan-progress.json')
    pointer=stored_pointer(owner)
    def keep_pointer():
        with own_directory(owner['common'],'plan-state-runs') as fd:
            return archive_raw(owner,pointer['run_id']+'.pointer.json',read_raw(fd,pointer_name(owner)))
    def done(what,archived,message='cleared; `init` can start the next run',**extra):
        return {'status':'ok','operation':'release','released':what,'archived':archived,'message':message,**extra}
    if state is None:
        if pointer is None:
            return no_run(owner)
        kept=keep_pointer()
        drop_pointer(owner)
        return done('pointer',[kept],run_id=pointer['run_id'])
    if isinstance(state,dict) and 'schema_version' not in state:
        kept=[archive_raw(owner,'legacy-'+hashlib.sha256(raw).hexdigest()[:12]+'.json',raw)]
        if pointer is not None:
            kept.append(keep_pointer())     # the run this file was written over is gone
            drop_pointer(owner)
        os.unlink('plan-progress.json',dir_fd=directory)
        return done('legacy display file',kept)
    validate(state)
    if not same_worktree(state['owner'],owner):
        if one_folder(owner,state['owner']['root'],directory):
            raise StateError('not released: '+second_path(owner,state),'conflict')
        if not (state['disposition']=='complete' or is_copy(state) or folder_gone(state)):
            raise StateError('not released: '+foreign_run(owner,state),'conflict')
        kept=archive_raw(owner,state['run_id']+'.json',raw)     # no operation can go on with it
        if pointer is not None and pointer['run_id']==state['run_id']:
            drop_pointer(owner)             # `git worktree move` keeps it
        os.unlink('plan-progress.json',dir_fd=directory)
        return done('run',[kept],run_id=state['run_id'])
    if pointer is not None and pointer['run_id']!=state['run_id']:
        kept=keep_pointer()                 # that run's state file is gone; this one stays
        drop_pointer(owner)
        return done('pointer',[kept],'cleared the pointer; '+run_facts(owner,state),run_id=pointer['run_id'])
    if state['disposition']=='complete':
        raise StateError('nothing to release: '+finished(owner,state),'conflict')
    if not branch_exists(owner,run_branch(owner,state)) and renamed_to(owner,state) is None:
        kept=archive_raw(owner,state['run_id']+'.json',raw)
        drop_pointer(owner)
        os.unlink('plan-progress.json',dir_fd=directory)
        return done('run',[kept],run_id=state['run_id'])
    raise StateError('not released: '+next_step(owner,state),'conflict')


def no_run(owner):
    return {'status':'no_active_plan','message':'no run in this folder: '+owner['root']}


def finished(owner,state):
    return run_facts(owner,state)+', and `init` starts over it\nrun: '+init_command(owner)


def init_command(owner):
    return run_command(owner,'init',{'plan':'<plan>','source':'<the owner request, quoted>','scope':'plan'},0)


def folder_gone(state):
    """Whether the folder the run was recorded in is gone and the run has been still for a
    day. A container sees one folder under another path, so a recent run may be at work."""
    return (not os.path.lexists(state['owner']['root'])
            and datetime.datetime.now(datetime.timezone.utc).timestamp()-updated_at(state)>=IDLE_SECONDS)


def is_copy(state):
    """Whether a run recorded in another folder is still on record there, as its state file or
    in its archive, so the file here is a copy that nobody works from."""
    try:
        with own_directory(state['owner']['root'],'.claude') as directory:
            own=read_json(directory,'plan-progress.json')
            if isinstance(own,dict) and own.get('run_id')==state['run_id'] and own.get('owner')==state['owner']:
                return True
            with own_directory(str(Path(state['owner']['root'])/'.claude'),ARCHIVE) as archive:
                return read_raw(archive,state['run_id']+'.json') is not None
    except (StateError,OSError,ValueError,RecursionError):
        return False


def one_folder(owner,there,directory=None):
    """Whether `there` is this same folder under a second path (a bind mount), so the state
    file there is this one and no copy. Two mounts of one folder may differ in device number:
    given our own folder open, a file made in it is looked for there too."""
    other=Path(there)/'.claude'
    try:
        if os.path.samefile(Path(owner['root'])/'.claude',other):
            return True
    except OSError:
        return False        # nothing there to be the same
    if directory is None:
        return False
    probe='.plan-state-probe-'+uuid.uuid4().hex
    os.close(os.open(probe,os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,0o600,dir_fd=directory))
    try:
        return os.path.lexists(other/probe)
    finally:
        os.unlink(probe,dir_fd=directory)


def second_path(owner,state):
    there=state['owner']['root']
    return (f"{run_facts(owner,state)}, and {there}, where that run was started, is the same folder under another path. "
            "Go on with it from there\nrun: "+run_command({'root':there},'show'))


def foreign_run(owner,state):
    """A state file written in another worktree, copied or moved here."""
    there=state['owner']['root']
    if one_folder(owner,there):
        return second_path(owner,state)
    if state['disposition']=='complete' or is_copy(state):
        return (f"{run_facts(owner,state)}, and that run belongs to the folder {there}: "
                +('it is finished' if state['disposition']=='complete' else 'this file is a copy of its state')
                +'. This clears it here only\nrun: '+run_command(owner,'release'))
    if folder_gone(state) and state['disposition'] not in ('working','repairing'):
        return (f"{run_facts(owner,state)}, and that run belongs to the folder {there}, which is not visible here. It "
                f"waits, so its silence since {state['updated']} proves nothing: it may be parked under that path, seen "
                "from a container. Ask the owner; if the folder was moved or deleted, `release` clears the run, keeping "
                "a copy\nrun: "+run_command({'root':there},'show'))
    if not os.path.lexists(there) and not folder_gone(state):
        return (f"{run_facts(owner,state)}, and that run belongs to the folder {there}, which is not visible here. It "
                f"changed at {state['updated']}, so it may be at work under that path, in a container for one. If the "
                "folder was moved, `release` clears the run a day after its last change\nrun: "
                +run_command({'root':there},'show'))
    if folder_gone(state):
        return (f"{run_facts(owner,state)}, and that run belongs to the folder {there}, which is gone. A run cannot "
                "follow a moved folder: clear it, keeping a copy, and `init` its plan again\nrun: "
                +run_command(owner,'release'))
    return (f"{run_facts(owner,state)}, and that run belongs to the worktree {there}, not to this one\nrun: "
            +run_command({'root':there},'show'))


def publish_pointer(owner,run_id):
    with own_directory(owner['common'],'plan-state-runs',True) as fd:
        replace_json(fd,pointer_name(owner),{'owner':owner,'run_id':run_id})


def read_owned(owner, directory, legacy=False, lost_ok=False):
    """The validated owned snapshot, or None when idle. Init and migrate write the
    snapshot before the pointer, so an interruption between them leaves a valid snapshot
    with no pointer: that is accepted here, and the next mutation republishes the pointer
    (execute). A pointer with no snapshot is never left by an interruption; only `recover`,
    which exists for that loss, passes lost_ok."""
    pointer=stored_pointer(owner)
    state=read_json(directory,'plan-progress.json')
    if state is None:
        if pointer is not None and (not same_owner(pointer['owner'],owner) or not lost_ok):
            raise lost_run(owner,pointer)
        return None
    if isinstance(state,dict) and 'schema_version' not in state:
        if legacy and pointer is None:
            return state
        raise legacy_file(owner,state,pointer)
    validate(state)
    if not same_worktree(state['owner'],owner):
        raise StateError(foreign_run(owner,state),'conflict')
    if pointer is not None and pointer['run_id']!=state['run_id']:
        raise StateError(f"{run_facts(owner,state)}, but the pointer {pointer_file(owner)} names another run, "
                         f"{pointer['run_id']}, whose state file is gone\nrun: "+run_command(owner,'release'))
    if not same_owner(state['owner'],owner):
        raise StateError(finished(owner,state) if state['disposition']=='complete' else next_step(owner,state),'conflict')
    need(pointer is None or same_owner(pointer['owner'],owner),'run pointer names another branch than its run')
    return state


def legacy_file(owner,state,pointer=None):
    """The refusal for a display file from a version that recorded no owner."""
    return StateError(f"{state.get('plan')} is {state.get('phase')} in a file from an older version, which records no "
        f"branch ({state_file(owner)})"+('' if pointer is None else ', written over the run its pointer names')
        +('. `migrate` carries it over if its work goes on; if not, clear it' if pointer is None else
          '. If that run goes on, move this file away and `recover` it; if not, clear both')
        +'\nrun: '+run_command(owner,'release'))


def authority(payload):
    need(text_field(payload.get('source')) and text_field(payload.get('scope')), 'actual owner source and scope required')
    auth={'source':payload['source'],'scope':payload['scope']}
    return {**auth,'id':digest(auth)}


def new_state(owner,payload):
    budget=payload.get('budget',1)
    need(integer(budget,1) and text_field(payload.get('plan')), 'plan and positive budget required')
    return {'schema_version':VERSION,'run_id':str(uuid.uuid4()),'revision':0,'owner':owner,
            'plan':payload['plan'],'phase':'preflight','stage':payload.get('stage',0),
            'task':payload.get('task',''),'task_desc':payload.get('task_desc',''),
            'updated':'','gate':None,'rounds':{'completed':0,'budget':budget,'active':None},
            'gate_accounts':{},'authorization':authority(payload),'disposition':'working',
            'qualification':'pending','blocker':None,'strategy':None,'receipts':{},'integrity':''}


def beside(name):
    path=Path(__file__).resolve().with_name(name+'.py')
    spec=importlib.util.spec_from_file_location(name,path)
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def closing_line(state):
    """(note, what is owed) of the plan's closing line at the run's end, each text or None.

    Owed: no `**Completed:**` or `**Abandoned:**` line, or `**Completed:**` over a `[~]` gate box, or a sub-plan
    nobody could read, that nobody accepted (closeout_state.py). A plan that is gone is over for every reader, so the run
    may end and the note says that nothing was checked. One that is there and cannot be read
    is refused at once."""
    plan=Path(state['owner']['root'])/state['plan'];closeout=beside('closeout_state')
    try:
        text=closeout.read_plan(plan)
    except FileNotFoundError:
        return f'no plan file at {plan}, so its closing line was not checked',None
    except (OSError,ValueError) as e:
        raise StateError(f'the run cannot finish: its plan cannot be read, so its closing line was not checked: {plan}: {failure(e)}.\n'
                         +('A plan is read up to 1 MiB: shorten it' if e.args[:1]==(errno.EFBIG,) else 'Make it readable')+', then finish again','conflict')
    return None,closeout.owed(text,plan,datetime.date.today().isoformat())


def transition(state,payload):
    need(state['disposition'] in ('working','repairing'),
         'resolve structured blocker before transitioning','conflict')
    operation_fields(payload,'transition')
    need(payload['phase'] in ('preflight','task','gate','closeout'), 'use structured blocker for stopping')
    if 'gate' in payload:
        gate_valid(payload['gate'])
        old=state['gate'];new=payload['gate'];rounds=state['rounds']
        if old and old['id']!=new['id']:
            need(rounds['active'] is None, 'cannot switch an active gate','conflict')
            state['gate_accounts'][old['id']]=rounds
            state['rounds']=state['gate_accounts'].pop(new['id'],
                {'completed':0,'budget':rounds['budget'],'active':None})
        elif old and old!=new and rounds['active']:
            rounds['active']['verification']=None
        state['gate']=new
    if payload['phase']=='task' and 'stage' in payload and 'task' not in payload:
        # A stage opens naming no task, so the last stage's task leaves the bar.
        state['task']='';state['task_desc']=''
    state.update(payload)


def worktree_digest(owner):
    """Bind actual repair bytes without storing payloads or invoking filters.

    Proof receipts and execution metadata are excluded; the code they describe is
    bound. Ignored files are not inferred dependencies and need an explicit check.
    """
    root=Path(owner['root'])
    h=hashlib.sha256()
    def frame(value):
        h.update(len(value).to_bytes(8,'big'));h.update(value)
    def git(directory,*args):
        # Enumeration is raw index metadata. No diff, filters or fsmonitor command.
        p=subprocess.run(['git','-c','core.fsmonitor=false','-C',str(directory),*args],
                         capture_output=True,timeout=10)
        need(p.returncode==0,'cannot fingerprint repair worktree')
        need(len(p.stdout)<=MAX_BYTES,'repair inventory too large for local protocol')
        return p.stdout
    def visit(directory,prefix=b'',depth=0):
        need(depth<=16,'repair submodule nesting exceeds protocol bound')
        frame(prefix);frame(git(directory,'rev-parse','--verify','HEAD'))
        entries={}
        for entry in git(directory,'ls-files','--stage','-z').split(b'\0'):
            if not entry:
                continue
            metadata,name=entry.split(b'\t',1)
            mode,oid,stage=metadata.split()
            need(stage==b'0','unmerged repair index cannot be verified')
            entries[name]=(mode,metadata)
        for name in git(directory,'ls-files','--others','--exclude-standard','-z').split(b'\0'):
            if name:
                entries.setdefault(name,(b'',b'untracked'))
        for name,(mode,metadata) in sorted(entries.items()):
            full=prefix+name
            if full.split(b'/',1)[0] in (b'proof',b'.claude'):
                continue
            path=directory/os.fsdecode(name)
            need(path.parent.resolve().is_relative_to(root),'repair file parent escapes repository')
            frame(full);frame(metadata)
            try:
                st=path.lstat()
            except FileNotFoundError:
                need(mode!=b'160000','repair submodule is not initialized')
                frame(b'missing');continue
            if mode==b'160000':
                need(stat.S_ISDIR(st.st_mode) and not path.is_symlink(),
                     'repair submodule must be checked out without a symlink')
                # An uninitialized submodule must not resolve to the parent repo.
                need(git(path,'rev-parse','--show-toplevel').strip()==os.fsencode(str(path)),
                     'repair submodule is not initialized')
                frame(b'submodule');visit(path,full+b'/',depth+1)
            elif stat.S_ISLNK(st.st_mode):
                frame(b'symlink');frame(os.fsencode(os.readlink(path)))
            else:
                need(stat.S_ISREG(st.st_mode),'repair fingerprint accepts regular files only')
                fd=os.open(path,os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd,'rb') as f:
                    opened=os.fstat(f.fileno())
                    need(stat.S_ISREG(opened.st_mode),'repair file changed type while reading')
                    frame(b'regular');frame(str(stat.S_IMODE(opened.st_mode)).encode())
                    content=hashlib.sha256()
                    for chunk in iter(lambda:f.read(65536),b''):
                        content.update(chunk)
                    frame(content.digest())
    visit(root)
    return h.hexdigest()


def round_operation(state,operation,payload):
    gate=state['gate'];rounds=state['rounds']
    need(gate is not None,'declare gate before round operations','conflict')
    need(payload.get('gate_id')==gate['id'],'round belongs to another gate','conflict')
    if operation=='begin-round':
        operation_fields(payload,'begin-round')
        need(state['disposition'] in ('working','repairing'),'new round prevented by disposition','conflict')
        need(rounds['active'] is None,'one round already active','conflict')
        need(rounds['completed']<rounds['budget'],'new round exceeds recorded authority','budget_exhausted')
        rounds['active']={'number':rounds['completed']+1,
                         'authorization_id':state['authorization']['id'],'verification':None}
        state['disposition']='repairing'
    else:
        active=rounds['active']
        need(active is not None,'no active round to verify or complete','conflict')
        if operation=='record-verification':
            verification_valid(gate,payload)
            active['verification']={**payload,'worktree_digest':worktree_digest(state['owner'])}
        else:
            operation_fields(payload,'complete-round')
            receipt=active['verification']
            need(receipt is not None,'active round has no verification','conflict')
            need(receipt['worktree_digest']==worktree_digest(state['owner']),
                 'repair bytes changed after verification','conflict')
            verification_valid(gate,{k:v for k,v in receipt.items() if k!='worktree_digest'})
            rounds['completed']+=1;rounds['active']=None
            if state['disposition']=='repairing':
                state['disposition']='working'
            return {'verification_verdict':'passed' if all(v=='passed' for v in receipt['checks'].values())
                    else 'failed','verification':receipt}
    return {}


def authorize(state,payload):
    operation_fields(payload,'authorize')
    amendment=authority(payload)
    need(amendment['scope']==state['authorization']['scope'],
         'owner source applies to another scope','conflict')
    previous=state['authorization']
    ceiling=payload.get('budget',state['rounds']['budget'])
    need(integer(ceiling,1),'positive explicit authorization ceiling required')
    previous_budget=state['rounds']['budget']
    saved_budgets={gate:account['budget'] for gate,account in state['gate_accounts'].items()}
    accounts=[state['rounds'],*state['gate_accounts'].values()]
    reserved=max(account['completed']+(account['active'] is not None) for account in accounts)
    need(ceiling>=reserved,'ceiling cannot erase completed or active work','conflict')
    state['authorization']=amendment;state['rounds']['budget']=ceiling
    for account in state['gate_accounts'].values():
        account['budget']=ceiling
    return {'authorization':amendment,'previous_authorization':previous,'budget':ceiling,
            'previous_budget':previous_budget,'previous_saved_gate_budgets':saved_budgets}


def set_blocker(state,payload):
    operation_fields(payload,'set-blocker')
    disposition=payload['disposition']
    need(disposition in DISPOSITIONS and disposition!='complete',
         'use finish with close-out evidence for completion')
    need(all(text_field(payload[k]) for k in ('prevented_operation','evidence','dependency')),
         'blocker needs prevented operation, original evidence and dependency')
    remaining=payload['remaining_work']
    need(isinstance(remaining,list) and len(remaining)<=64
         and all(text_field(v) for v in remaining),'remaining runnable work must be explicit')
    cancelled=payload.get('cancelled',False)
    need(type(cancelled) is bool,'cancellation must be an explicit boolean')
    old=state['blocker']
    need(not isinstance(old,dict) or not old.get('cancelled')
         or old.get('cancel_authorization_id')!=state['authorization']['id']
         or (cancelled and disposition=='awaiting_owner_decision'),
         'cancellation remains in force until fresh owner authorization','conflict')
    if cancelled:
        need(disposition=='awaiting_owner_decision' and text_field(payload.get('owner_source')),
             'cancellation needs actual owner source and decision disposition')
    if disposition=='handoff':
        need(text_field(payload.get('reason')),'handoff needs original measured reason and reference')
    handoff_id_valid(disposition,payload)
    if disposition in ('working','repairing'):
        need(disposition!='repairing' or state['rounds']['active'] is not None,
             'repairing disposition requires reserved work','conflict')
        state['blocker']=None;state['phase']='gate' if disposition=='repairing' else 'task'
    else:
        state['blocker']={**payload,'cancel_authorization_id':state['authorization']['id'] if cancelled else None}
        state['phase']='handoff' if disposition=='handoff' else 'blocked'
    state['disposition']=disposition
    return {'blocker':state['blocker'],'disposition':disposition}


def migrate(owner,legacy,payload):
    operation_fields(payload,'migrate')
    need(isinstance(legacy,dict) and 'schema_version' not in legacy, 'only readable legacy state migrates')
    ev=payload.get('legacy_evidence')
    if 'remediation_round' not in legacy:
        need(isinstance(ev,dict) and text_field(ev.get('source')) and
             type(ev.get('completed')) is int and ev['completed']==0
             and ev.get('disposition')=='completed', 'missing legacy counter requires evidenced zero work')
        rnd=0
    else:
        rnd=legacy['remediation_round']
    budget=legacy.get('remediation_budget',2)
    need(integer(rnd) and integer(budget,1) and rnd<=budget, 'invalid legacy counter')
    state=new_state(owner,{'plan':legacy.get('plan'),'budget':budget,
                          'source':payload['source'],'scope':payload['scope']})
    if rnd:
        need(isinstance(ev,dict) and text_field(ev.get('source')) and
             ev.get('disposition') in ('active','completed'), 'ambiguous legacy round requires evidence')
        gate_valid(ev.get('gate'));state['gate']=ev['gate']
        state['rounds']['completed']=rnd-(ev['disposition']=='active')
        if ev['disposition']=='active':
            state['rounds']['active']={'number':rnd,'authorization_id':state['authorization']['id'],
                                      'verification':None,'migration_source':ev['source']}
        else:
            need(isinstance(ev.get('verification'),dict), 'completed legacy round requires original verification')
            verification_valid(state['gate'],ev['verification'])
            state['strategy']={'migration_evidence':ev}
    for key in ('phase','stage','task','task_desc'):
        if key in legacy:
            state[key]=legacy[key]
    if state['phase'] in ('blocked','handoff'):
        original_phase=state['phase'];blocker=payload.get('legacy_blocker')
        need(isinstance(blocker,dict),'legacy stop requires evidenced structured disposition')
        allowed=('handoff',) if original_phase=='handoff' else ('waiting_external','awaiting_owner_decision')
        need(blocker.get('disposition') in allowed,'legacy stop cannot migrate into runnable work')
        set_blocker(state,blocker)
    else:
        need('legacy_blocker' not in payload,'legacy blocker does not match stop phase')
    return state


def evidence_identity(item):
    """The caller's hash, checked against the file now, so a record cannot name evidence
    that is not there. It proves which bytes were cited, not that they are true."""
    fields(item,('path','sha256'))
    need(text_field(item['path']) and os.path.isabs(item['path']) and is_sha256(item['sha256']),
         'source evidence needs an absolute path and a sha256')
    fd=os.open(item['path'],os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd,'rb') as f:
        need(stat.S_ISREG(os.fstat(f.fileno()).st_mode),'source evidence must be a regular file')
        content=hashlib.sha256()
        for chunk in iter(lambda:f.read(65536),b''):
            content.update(chunk)
    need(content.hexdigest()==item['sha256'],'source evidence differs from its recorded hash','conflict')
    return {'path':item['path'],'sha256':item['sha256']}


def only_pointer_to(owner,run_id):
    with own_directory(owner['common'],'plan-state-runs') as fd:
        for name in os.listdir(fd):
            if name.endswith('.json') and name!=pointer_name(owner):
                other=read_json(fd,name)
                need(isinstance(other,dict) and other.get('run_id')!=run_id,
                     'another worktree also claims this run, or its pointer is invalid; recovery is ambiguous')


def recover(owner,pointer,state,payload,operation_id):
    """Rebuild a lost snapshot from evidence, keeping the run's identity and spent work.
    It starts blocked and names what it cannot know; it grants nothing."""
    need(state is None,'run has a snapshot; recovery never replaces one','conflict')
    need(pointer is not None,'no owned run to recover')
    operation_fields(payload,'recover')
    need(payload['run_id']==pointer['run_id'],'recovery names another run','conflict')
    only_pointer_to(owner,pointer['run_id'])
    counts=payload['rounds']
    fields(counts,('completed','budget','reserved'))
    completed=counts['completed'];reserved=counts['reserved']
    need(integer(completed) and integer(counts['budget'],1) and type(reserved) is bool
         and completed+reserved<=counts['budget'],'recovered round counts required, within the ceiling')
    need(isinstance(payload['source_evidence'],list),'source evidence must be a list')
    count=len(payload['source_evidence'])
    round_evidence_valid(payload['round_evidence'],completed,count)
    citation_valid(payload['budget_source'],count)
    gate_valid(payload['gate'])
    known_ids_valid(payload['known_operation_ids'])
    need(operation_id not in payload['known_operation_ids'],'recovery reuses a pre-loss operation id','conflict')
    source=payload.get('reservation_source')
    need(reserved==('reservation_source' in payload),'a reserved round, and only one, needs its source')
    if reserved:
        citation_valid(source,count)
    sources=[evidence_identity(item) for item in payload['source_evidence']]
    state=new_state(owner,{k:payload[k] for k in ('plan','source','scope','stage','task','task_desc')
                           if k in payload}|{'budget':counts['budget']})
    state['run_id']=payload['run_id'];state['gate']=payload['gate']
    state['rounds']['completed']=completed
    if reserved:
        state['rounds']['active']={'number':completed+1,'authorization_id':state['authorization']['id'],
                                   'verification':None,'recovery_source':source}
    accounts=payload['gate_accounts']
    need(isinstance(accounts,dict) and payload['gate']['id'] not in accounts,
         'a saved account is for another gate')
    account_sources={}
    for gate_id,account in accounts.items():
        fields(account,('completed','budget','source'))
        citation_valid(account['source'],count)
        state['gate_accounts'][gate_id]={'completed':account['completed'],'budget':account['budget'],'active':None}
        account_sources[gate_id]=account['source']
    set_blocker(state,{'disposition':'awaiting_owner_decision',
                       'prevented_operation':'new rounds, round completion, finish and runnable work',
                       'evidence':'owned snapshot lost; this run was rebuilt from the recovery record',
                       'dependency':'owner review of the recovered history (resolve-recovery)',
                       'remaining_work':payload.get('remaining_work',[])})
    state['qualification']='blocked'
    state['recovery']={'source_evidence':sources,'last_known':payload['last_known'],
                       'known_operation_ids':payload['known_operation_ids'],
                       'round_evidence':payload['round_evidence'],'budget_source':payload['budget_source'],
                       'reservation_source':source,
                       'account_sources':account_sources,'missing_history':list(RECOVERY_MISSING),
                       'recovered_under':payload['source'],
                       'resolution':None}
    return state


def resolve_recovery(state,payload):
    operation_fields(payload,'resolve-recovery')
    record=state.get('recovery')
    need(record is not None and record['resolution'] is None,'no unresolved recovery','conflict')
    need(authority(payload)['scope']==state['authorization']['scope'],
         'owner source applies to another scope','conflict')
    # Against the record, not the current authorization: `authorize` may have replaced that.
    need(payload['source']!=record['recovered_under'],
         'the review needs its own owner source, not the one the recovery cited','conflict')
    need(text_field(payload['evidence']),'resolving a recovery needs evidence of the review')
    record['resolution']={'source':payload['source'],'evidence':payload['evidence']}
    return {'resolution':record['resolution']}


def strategy_valid(payload):
    operation_fields(payload,'strategy-review')
    need(text_field(payload['gate_id']),'strategy gate identity required')
    checkpoint=payload['checkpoint']
    fields(checkpoint,('after_completed','source'))
    need(integer(checkpoint['after_completed'],1) and text_field(checkpoint['source']),
         'authored checkpoint and source required')
    observations=payload['observations']
    need(isinstance(observations,list) and len(observations)<=256,'bounded observations required')
    rounds=set()
    for observation in observations:
        fields(observation,('round','defect_families','verified_gain','false_rejections','cost_ms','evidence'))
        number=observation['round'];families=observation['defect_families']
        need(integer(number,1) and number not in rounds,'unique observed round required')
        rounds.add(number)
        need(isinstance(families,list) and len(families)<=64 and
             all(text_field(family) for family in families) and len(families)==len(set(families)),
             'typed unique defect families required')
        need(text_field(observation['evidence']),'observation evidence required')
        for key in ('verified_gain','cost_ms'):
            value=observation[key]
            need(value is None or (type(value) in (int,float) and abs(value)<=10**15 and math.isfinite(value)
                 and (key!='cost_ms' or value>=0)), 'finite observation or null required')
        need(observation['false_rejections'] is None or integer(observation['false_rejections']),
             'false rejections must be measured count or null')
    need(payload['assessment'] in ('unknown','continue_repair','consider_redesign','owner_decision'),
         'explicit strategy assessment required')
    alternatives=payload['alternatives']
    need(isinstance(alternatives,list) and 1<=len(alternatives)<=16,'bounded alternatives required')
    for alternative in alternatives:
        fields(alternative,('kind','scope','evidence'))
        need(alternative['kind'] in ('repair','redesign','diagnosis') and
             alternative['scope'] in ('existing','new') and text_field(alternative['evidence']),
             'alternative kind, scope and evidence required')


def strategy_review(state,payload):
    if payload=={}:
        saved=state['strategy']
        if isinstance(saved,dict) and saved.get('gate_id')==state['gate']['id']:
            return strategy_review(state,saved)
        need(state['rounds']['completed']<2,'two-round checkpoint needs authored assessment',
             'strategy_review_due')
        raise StateError('default checkpoint has not been reached','conflict')
    strategy_valid(payload)
    need(state['gate'] is not None and payload['gate_id']==state['gate']['id'],
         'strategy belongs to another gate','conflict')
    completed=state['rounds']['completed']
    need(completed>=payload['checkpoint']['after_completed'],
         'authored checkpoint has not been reached','conflict')
    need(all(o['round']<=completed for o in payload['observations']),
         'observation refers to uncompleted work')
    observations=sorted(payload['observations'],key=lambda o:o['round'])
    families=[family for o in observations for family in o['defect_families']]
    gains=[o['verified_gain'] for o in observations]
    costs=[o['cost_ms'] for o in observations]
    # Simple suggestions, explicitly advisory. Missing values cannot fire a rule.
    repeated=any(families.count(family)>1 for family in set(families))
    no_gain=len(gains)>=2 and all(g is not None and g<=0 for g in gains)
    rising=len(costs)>=2 and all(c is not None for c in costs) and costs[-1]>costs[0]
    any_measurement=bool(families) or any(o[k] is not None for o in observations
                          for k in ('verified_gain','false_rejections','cost_ms'))
    assessment={'severity':'advisory','signal':
        'review_suggested' if repeated or no_gain or rising else
        'no_advisory_trigger' if any_measurement else 'unknown',
        'repeated_families':sorted(f for f in set(families) if families.count(f)>1),
        'no_verified_gain':no_gain,'rising_cost':rising,
        'available_cost_ms':[c for c in costs if c is not None],
        'owner_decision_required':payload['assessment']=='owner_decision' or
             any(a['scope']=='new' for a in payload['alternatives']),
        'corpus':'audit-and-benign-v1','calibration':'uncalibrated-advisory'}
    state['strategy']=payload
    return {'strategy_assessment':assessment}


def mutate(state,operation,payload):
    if state['disposition']=='complete':
        raise StateError('terminal run cannot be mutated: '+finished(state['owner'],state),'conflict')
    record=state.get('recovery')
    if record is not None and record['resolution'] is None:
        need(operation in RECOVERY_ALLOWED,'recovered history is unresolved: '+operation+' refused','conflict')
        need(operation!='set-blocker' or payload.get('disposition') not in ('working','repairing'),
             'recovered history is unresolved: runnable work refused','conflict')
        need(operation!='authorize' or payload.get('budget',state['rounds']['budget'])<=state['rounds']['budget'],
             'recovered history is unresolved: no ceiling increase','conflict')
    if operation=='transition':
        transition(state,payload)
    elif operation in ('begin-round','record-verification','complete-round'):
        return round_operation(state,operation,payload)
    elif operation=='authorize':
        return authorize(state,payload)
    elif operation=='set-blocker':
        return set_blocker(state,payload)
    elif operation=='strategy-review':
        return strategy_review(state,payload)
    elif operation=='resolve-recovery':
        return resolve_recovery(state,payload)
    elif operation=='finish':
        operation_fields(payload,'finish')
        need(text_field(payload['evidence']),'finish needs close-out evidence','conflict')
        if state['rounds']['active'] is not None:
            raise StateError('finish needs no active round: '+next_step(state['owner'],state),'conflict')
        note,owed=closing_line(state)
        if owed:
            raise StateError('the run cannot finish: '+owed+'\nthen finish again','conflict')
        state['disposition']='complete';state['phase']='closeout'
        state['blocker']={'closeout_evidence':payload['evidence']}
        return {**({'note':note} if note else {}),**after_finish(state)}
    else:
        raise StateError('operation not implemented: '+operation)
    return {}


def after_finish(state):
    """{'next': …} for the receipt when the plan has a master: what the run's end leaves to do
    there. The run is over either way, so a fault here refuses nothing."""
    try:
        text=beside('closeout_state').after_finish(Path(state['owner']['root'])/state['plan'])
    except Exception:
        text=''
    return {'next':text} if text else {}


def admissible(repo,operation,expected,operation_id):
    """The refusals no payload can change, so a caller can learn them without sending one."""
    owner=owner_of(repo)
    if owner['branch'] is None:
        raise detached(owner)
    need(integer(expected) and text_field(operation_id), 'expected revision and operation id required')
    try:
        with own_directory(owner['root'],'.claude') as directory:
            state=read_json(directory,'plan-progress.json')
    except FileNotFoundError:
        state=None
    # A legacy file is what `migrate` exists for, so only it may wait for its document.
    if isinstance(state,dict) and 'schema_version' not in state:
        if operation!='migrate':
            raise legacy_file(owner,state,stored_pointer(owner))
    elif state is not None:
        validate(state)
    return {'status':'ok'}


def execute(repo,operation,payload,expected=None,operation_id=None):
    owner=owner_of(repo)
    if operation not in ('show','release') and owner['branch'] is None:
        raise detached(owner)
    if operation=='show':
        operation_fields(payload,'show')
        try:
            with own_directory(owner['root'],'.claude') as directory:
                run=worktree_run(owner,directory)
                if run and run['disposition']=='complete' and not same_owner(run['owner'],owner):
                    # A finished run on another branch is history, not this branch's run.
                    return no_run(owner)
                state=read_owned(owner,directory)
        except FileNotFoundError:
            pointer=stored_pointer(owner)
            if pointer is not None:
                raise lost_run(owner,pointer)
            state=None
        return no_run(owner) if state is None else {'status':'ok','state':state}
    if operation=='release':
        operation_fields(payload,'release')
        with own_directory(owner['root'],'.claude',True) as directory, state_lock(directory):
            return release(owner,directory)
    need(integer(expected) and text_field(operation_id), 'expected revision and operation id required')
    with own_directory(owner['root'],'.claude',True) as directory:
        with state_lock(directory):
            over=None;left={}
            if operation=='init':
                run=worktree_run(owner,directory)
                if run and holds_no_live_work(owner,run,payload):
                    if operation_id in run['receipts']:
                        # That run's own init, replayed: its receipt, never a new run.
                        old=run['receipts'][operation_id]
                        need(old['request']==digest({'operation':operation,'payload':payload}),
                             'operation id reused with changed payload','conflict')
                        return old['receipt']
                    over=run
            state=None if over else read_owned(owner,directory,legacy=operation=='migrate',
                                                   lost_ok=operation=='recover')
            if state and state.get('schema_version')==VERSION:
                if state['disposition']=='complete':
                    # A finish interrupted after its snapshot, or one from before 5.4.0.
                    left=tidy_pointer(owner)
                elif read_pointer(owner) is None:
                    # An init or migrate interrupted after its snapshot and before its pointer.
                    publish_pointer(owner,state['run_id'])
            request=digest({'operation':operation,'payload':payload})
            if state and state.get('schema_version')==VERSION and operation_id in state['receipts']:
                old=state['receipts'][operation_id]
                need(old['request']==request,'operation id reused with changed payload','conflict')
                return {**old['receipt'],**left}
            if state and operation_id in state.get('recovery',{}).get('known_operation_ids',()):
                raise StateError('operation id ran before the snapshot was lost','conflict')
            if operation=='init' and state is not None and state.get('schema_version')==VERSION:
                raise StateError('run already exists: '+next_step(owner,state),'conflict')
            revision=state.get('revision',0) if state else 0
            need(revision==expected,f'expected revision is stale: the current revision is {revision}','conflict')
            if operation=='strategy-review' and payload=={}:
                need(state is not None,'no active plan to assess')
                return {'status':'ok','run_id':state['run_id'],'revision':revision,
                        **strategy_review(state,payload)}
            details={}
            filled(payload)
            if operation=='init':
                operation_fields(payload,'init')
                need(state is None,'run already exists','conflict')
                state=new_state(owner,payload)
                if over:
                    details={'archived':archived_run(owner,over)}
            elif operation=='migrate':
                state=migrate(owner,state,payload)
                details={'legacy_evidence':payload.get('legacy_evidence'),
                         'legacy_blocker':payload.get('legacy_blocker')}
            elif operation=='recover':
                state=recover(owner,read_pointer(owner),state,payload,operation_id)
            else:
                need(state is not None,'no run in this folder: '+owner['root']+'\nrun: '+init_command(owner))
                completing_active=(state['rounds']['active'] is not None and
                                   operation in ('record-verification','complete-round'))
                need(len(state['receipts'])<MAX_RECEIPTS
                     or operation in ('finish','set-blocker','authorize','strategy-review','resolve-recovery')
                     or completing_active,
                     'receipt capacity reached; finish/archive before another run','conflict')
                details=mutate(state,operation,payload)
            state['revision']=revision+1
            state['updated']=datetime.datetime.now(datetime.timezone.utc).isoformat()
            rounds=state['rounds']
            state['remediation_round']=rounds['completed']+(rounds['active'] is not None)
            state['remediation_budget']=rounds['budget']
            receipt={'status':'ok','run_id':state['run_id'],'revision':state['revision'],
                     'operation_id':operation_id,'operation':operation,**details}
            state['receipts'][operation_id]={'request':request,'receipt':receipt}
            state['integrity']=digest({k:v for k,v in state.items() if k!='integrity'})
            validate(state)
            if over:
                archive_run(owner,over)     # only once nothing can refuse the new run
            # Snapshot first, pointer second: an interruption between them leaves a valid
            # snapshot the next mutation repairs, never a pointer with nothing behind it.
            replace_json(directory,'plan-progress.json',state)
            if operation in ('init','migrate'):
                publish_pointer(owner,state['run_id'])
            elif operation=='finish':
                # A finished run is read from its snapshot. Its pointer would outlive a
                # removed worktree and refuse the next one that takes the same name.
                left=tidy_pointer(owner)
            return {**receipt,**left}


def result(repo,operation,payload,expected=None,operation_id=None):
    return guarded(execute,repo,operation,payload,expected,operation_id)


def failure(e):
    """An OS error by its name and path, any other by its type alone."""
    if isinstance(e,OSError) and e.errno:
        return f"OSError {errno.errorcode.get(e.errno,e.errno)} {e.filename or ''}".rstrip()
    return type(e).__name__


def guarded(function,*args):
    try:
        return function(*args)
    except StateError as e:
        return {'status':e.status,'message':str(e)}
    except (OSError,ValueError,TypeError,KeyError,AttributeError,RecursionError,
            subprocess.SubprocessError) as e:
        # RecursionError: a deeply nested snapshot, pointer or payload is invalid state.
        return {'status':'state_error','message':'invalid state or instrument failure: '+failure(e)}


def budget_result(repo):
    outcome=result(repo,'show',{})
    if outcome['status']!='ok':
        return outcome
    state=outcome['state'];rounds=state['rounds']
    record=state.get('recovery')
    if record is not None and record['resolution'] is None:
        return {'status':'conflict','message':'recovered history is unresolved: no round may start or finish'}
    if rounds['active'] is not None:
        return {'status':'ok','message':'active authorized round may finish'}
    if rounds['completed']>=rounds['budget']:
        return {'status':'budget_exhausted','message':'new round requires evidenced owner extension'}
    return {'status':'ok','message':'begin-round is the authority to reserve new work'}
