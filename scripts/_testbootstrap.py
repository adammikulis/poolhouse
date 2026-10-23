"""Check test dependencies before the runner imports them."""
import sys

import envcheck

status, text = envcheck.report(['dev', 'gate'] if sys.argv[1:2] == ['gate'] else ['dev'])
if status:
    raise SystemExit(text)
