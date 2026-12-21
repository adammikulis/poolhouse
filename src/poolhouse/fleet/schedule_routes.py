"""The jobs with a schedule of this account (`poolhouse.schedule_record`): ``/ui/schedule`` lists them, ``/ui/schedule/ID`` is one with
the end of its output, and ``POST /ui/schedule/ID/cancel`` cancels it. Answered to this computer alone, to a window signed in with
a credential only, in a pool nobody founded too. No route creates or changes what a job runs: a job is made only by `poolhouse
schedule add`, so no page or request can cause a run.
"""

from __future__ import annotations

import re

from poolhouse import daily_checks, schedule_record as record

ROUTE = re.compile(r"/ui/schedule(?:/([^/]+)(/cancel)?)?")
BY = "the person in the app"


class ScheduleRoutes:
    def route(self) -> bool:
        match = ROUTE.fullmatch(self.path)
        if match is None:
            return super().route()
        if self.client_ip not in {"127.0.0.1", "::1"} or not self.ui.host_ok(self.host_header):
            self.send(403, {"error": "jobs with a schedule are shown on the computer that runs them"})
            return True
        job, cancel = match[1], bool(match[2])
        if self.method != ("POST" if cancel else "GET"):
            self.send(405, {"error": "jobs with a schedule are shown and cancelled here, and made with `poolhouse schedule add`"})
            return True
        # a pool nobody founded asks no sign-in, and another account or a sandbox may reach loopback: tasks, output and a
        # cancel need a credential
        if not self.ui.credentialed(self.cookie):
            self.send(403, {"error": "jobs with a schedule are shown to a window Poolhouse signed in: open the page with `poolhouse "
                                     "open`, or run `poolhouse schedule list` and `poolhouse schedule cancel ID`"})
            return True
        try:
            if job is None:
                self.send(200, {"jobs": [record.view(one) for one in reversed(record.jobs())], "checks": daily_checks.report(),
                                "reaped": daily_checks.reaped()})
            elif not record.ID.fullmatch(job) or (found := record.load(job)) is None:
                self.send(404, {"error": "no such job with a schedule"})
            elif cancel:
                self.send(200, {"job": record.view(record.cancel(job, BY))})
            else:
                self.send(200, {"job": record.view(found), "output": record.log_tail(job)})
        except (record.Refused, OSError) as why:
            self.send(409, {"error": str(why)})
        return True
