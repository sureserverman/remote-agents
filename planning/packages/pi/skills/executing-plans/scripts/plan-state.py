#!/usr/bin/env python3
"""JSON protocol entry point. All user-state errors have explicit exits."""
import argparse
import json
from pathlib import Path
import sys

sys.dont_write_bytecode=True
from plan_state import EXITS, MAX_BYTES, PAYLOAD_FIELDS, admissible, guarded, result

# Reading stdin blocks until it closes, so a caller's open socket would hang these.
NO_DOCUMENT=('show','release')
OPERATIONS=('init','show','transition','begin-round','record-verification','complete-round',
    'authorize','set-blocker','strategy-review','migrate','finish','recover','resolve-recovery','release')


# What a caller sends, per operation: one complete payload each, built from the fields
# PAYLOAD_FIELDS requires. The JSON goes on stdin; the revision is the last receipt's (0
# for init, migrate and recover), and the id is new for each call. Each is run at the
# point it belongs by test-plan-state.py, so an example the script refuses fails there,
# and each printed call is shell-parsed there: a placeholder holds no apostrophe.
GATE='{"id": "stage-1", "repair_revision": "<commit>", "checks": ["<check>"]}'
CITE='{"evidence": 0, "at": "<where in that file>"}'
PAYLOADS={'init':('{"plan": "<plan>", "source": "<the owner request, quoted>", "scope": "plan"}',0),
    'transition':('{"phase": "task", "stage": 1, "task": "1.1", "task_desc": "<title>"}',2),
    'begin-round':('{"gate_id": "stage-1"}',5),
    'record-verification':('{"gate_id": "stage-1", "repair_revision": "<commit>", '
        '"evidence": "<what ran, and its result>", "checks": {"<check>": "passed"}}',6),
    'complete-round':('{"gate_id": "stage-1"}',7),
    'authorize':('{"source": "<the owner request, quoted>", "scope": "plan", "budget": 3}',4),
    'set-blocker':('{"disposition": "awaiting_owner_decision", "prevented_operation": '
        '"<the step it stops>", "evidence": "<what was seen>", "dependency": "<what it waits on>", '
        '"remaining_work": []}',7),
    'strategy-review':('{"gate_id": "stage-1", "checkpoint": {"after_completed": 1, "source": '
        '"<the plan line>"}, "observations": [{"round": 1, "defect_families": ["<family>"], '
        '"verified_gain": null, "false_rejections": null, "cost_ms": null, "evidence": '
        '"<the round report>"}], "assessment": "continue_repair", "alternatives": [{"kind": '
        '"repair", "scope": "existing", "evidence": "<why>"}]}',8),
    'migrate':('{"source": "<the owner request, quoted>", "scope": "plan", "legacy_evidence": '
        '{"source": "<where the legacy state says no round ran>", "completed": 0, '
        '"disposition": "completed"}}',0),
    'finish':('{"evidence": "<the Completed line and its commit>"}',9),
    'recover':('{"run_id": "<the run id the pointer names>", "plan": "<plan>", "source": '
        '"<the owner request, quoted>", "scope": "plan", "gate": '+GATE+', "rounds": '
        '{"completed": 0, "budget": 2, "reserved": false}, "round_evidence": [], "last_known": '
        '{"revision": 5, "operation": "transition", "source": '+CITE+'}, "known_operation_ids": '
        '["<an id that ran>"], "source_evidence": [{"path": "<absolute path>", "sha256": '
        '"<its sha256>"}], "budget_source": '+CITE+', "gate_accounts": {}}',0),
    'resolve-recovery':('{"source": "<the owner review, quoted>", "scope": "plan", '
        '"evidence": "<what the owner reviewed>"}',2)}
SCRIPT_PATH='<planning-plugin>/skills/executing-plans/scripts/plan-state.py'


def example_for(operation):
    op=operation or 'transition'
    if op in NO_DOCUMENT:
        return 'python3 '+SCRIPT_PATH+' '+op+' --repo <repo>'
    payload,revision=PAYLOADS[op]
    return ("echo '"+payload+"' | python3 "+SCRIPT_PATH+" "+op+" --repo <repo> "
            "--expected-revision "+str(revision)+" --operation-id <id>")


def operation_help(op):
    """`<op> --help`: the payload's fields, from the table the validation reads, and a call."""
    required,optional=PAYLOAD_FIELDS[op]
    if op in NO_DOCUMENT:
        lines=[f'usage: plan-state.py {op} --repo <repo>','reads no payload']
    else:
        lines=[f'usage: plan-state.py {op} --repo <repo> --expected-revision <the last '
               'receipt\'s revision> --operation-id <a new id>  (the JSON payload on stdin)',
               'required fields: '+', '.join(required),
               'optional fields: '+(', '.join(optional) or '(none)')]
        if op=='strategy-review':
            lines.append('an empty payload {} re-reads the saved assessment for the gate in hand')
        lines.append('an apostrophe in your text ends the shell quotes of the example: write it \\u0027')
    return '\n'.join(lines+['example: '+example_for(op)])


def operations_help():
    rows=[f'  {op:<20} {", ".join(PAYLOAD_FIELDS[op][0]) or "(no payload)"}' for op in OPERATIONS]
    return ('operations and their required payload fields '
            '(`plan-state.py <operation> --help` prints the optional ones and an example):\n'
            +'\n'.join(rows))


def positional_operation(argv):
    """The operation argument, skipping each option's value (`--operation-id finish`)."""
    skip=False
    for a in argv:
        if skip:
            skip=False
        elif a in ('--repo','--expected-revision','--operation-id'):
            skip=True
        elif not a.startswith('-'):
            return a if a in OPERATIONS else None
    return None


def field_refusal(message):
    """A refusal for the payload's shape, which the example answers (an empty document's
    message carries a prefix, so this matches anywhere in it)."""
    return any(m in message for m in ('missing payload fields','unknown payload fields',
                                      'payload must be an object'))


class ExampleParser(argparse.ArgumentParser):
    """An argument error ends with `example: <a call this parser accepts>`. `check`
    (namespace -> problem or None) holds the rules argparse cannot state, such as a flag
    another flag needs, so they fail here, with the example, before the script acts."""

    def __init__(self, *args, example=None, check=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.example = example
        self.check = check

    def parse_known_args(self, args=None, namespace=None):
        namespace, extras = super().parse_known_args(args, namespace)
        problem = self.check(namespace) if self.check else None
        if problem:
            self.error(problem)
        return namespace, extras

    def error(self, message):
        self.print_usage(sys.stderr)
        tail = f"example: {self.example}\n" if self.example else ""
        self.exit(2, f"{self.prog}: error: {message}\n{tail}")


def main():
    parser=ExampleParser(example=example_for(None),epilog=operations_help(),
                         formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('operation',choices=OPERATIONS)
    op=positional_operation(sys.argv[1:])
    if op and any(a in ('-h','--help') for a in sys.argv[1:]):
        print(operation_help(op))
        return 0
    parser.add_argument('--repo',type=Path,default=Path.cwd())
    parser.add_argument('--expected-revision',type=int)
    parser.add_argument('--operation-id')
    args=parser.parse_args()
    takes_document=args.operation not in NO_DOCUMENT
    if takes_document:
        refusal=guarded(admissible,args.repo,args.operation,args.expected_revision,args.operation_id)
        if refusal['status']!='ok':
            print(json.dumps(refusal,sort_keys=True))
            if args.expected_revision is None or not args.operation_id:
                print('example: '+example_for(args.operation),file=sys.stderr)
            return EXITS[refusal['status']]
    try:
        # A closed stdin has no file object at all: it is a caller sending no document.
        # A non-blocking stdin with nothing waiting reads as None: also no document.
        raw=(sys.stdin.buffer.read(MAX_BYTES+1) if takes_document and sys.stdin else b'') or b''
        if len(raw)>MAX_BYTES:
            raise ValueError('payload too large')
        payload=json.loads(raw.strip() or b'{}')
        output=result(args.repo,args.operation,payload,args.expected_revision,args.operation_id)
        if not raw.strip() and takes_document and output['status'] not in ('ok','no_active_plan'):
            output['message']=args.operation+' (empty document): '+output['message']
        if output['status']!='ok' and field_refusal(output.get('message','')):
            print('example: '+example_for(args.operation),file=sys.stderr)
    except OSError:
        output={'status':'state_error','message':args.operation+': stdin cannot be read'}
    except (ValueError,UnicodeError,RecursionError):
        # RecursionError: a deeply nested payload is invalid input, not a crash.
        output={'status':'state_error','message':'invalid JSON payload; in your text write a double quote as \\" and a backslash as \\\\, and in an echo \'...\' call an apostrophe as \\u0027'}
    print(json.dumps(output,sort_keys=True))
    return EXITS[output['status']]


if __name__=='__main__':
    sys.exit(main())
