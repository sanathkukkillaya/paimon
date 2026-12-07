import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from celestia.worker import (  # noqa: E402
    CANCELED,
    COMPLETE,
    RUNNING,
    ApprovalResume,
    WorkerCapabilities,
    WorkerEvent,
    WorkerRequest,
    WorkerResult,
)


class FakeWorker:
    def __init__(self):
        self._states = {}
        self._events = {}

    def capabilities(self):
        return WorkerCapabilities(name="fake", tools=("current_time",), supports_artifacts=False)

    def submit(self, request: WorkerRequest):
        self._states[request.task_id] = RUNNING
        self._events.setdefault(request.task_id, []).append(
            WorkerEvent(request.task_id, "worker.submitted", {"prompt": request.prompt})
        )
        return WorkerResult(request.task_id, RUNNING, "started")

    def status(self, task_id: str):
        return WorkerResult(task_id, self._states.get(task_id, "missing"))

    def events(self, task_id: str):
        return list(self._events.get(task_id, []))

    def cancel(self, task_id: str):
        self._states[task_id] = CANCELED
        self._events.setdefault(task_id, []).append(WorkerEvent(task_id, "worker.canceled"))
        return WorkerResult(task_id, CANCELED, "canceled")

    def resume_approval(self, resume: ApprovalResume):
        state = COMPLETE if resume.approved else CANCELED
        self._states[resume.task_id] = state
        self._events.setdefault(resume.task_id, []).append(
            WorkerEvent(resume.task_id, "worker.approval_resumed", {"approval_id": resume.approval_id})
        )
        return WorkerResult(resume.task_id, state)


class WorkerContractTests(unittest.TestCase):
    def test_capabilities_are_plain_data(self):
        caps = WorkerCapabilities(name="paimon", tools=("web_search", "current_time"))

        self.assertEqual(caps.name, "paimon")
        self.assertTrue(caps.supports_cancel)
        self.assertEqual(caps.tools, ("web_search", "current_time"))

    def test_fake_worker_submit_status_and_events(self):
        worker = FakeWorker()
        request = WorkerRequest(task_id="t1", prompt="hello", allowed_tools=("current_time",))

        result = worker.submit(request)

        self.assertEqual(result.state, RUNNING)
        self.assertEqual(worker.status("t1").state, RUNNING)
        self.assertEqual(worker.events("t1")[0].type, "worker.submitted")

    def test_fake_worker_cancel(self):
        worker = FakeWorker()
        worker.submit(WorkerRequest(task_id="t1", prompt="hello"))

        result = worker.cancel("t1")

        self.assertEqual(result.state, CANCELED)
        self.assertEqual(worker.events("t1")[-1].type, "worker.canceled")

    def test_fake_worker_resume_approval(self):
        worker = FakeWorker()
        worker.submit(WorkerRequest(task_id="t1", prompt="hello"))

        result = worker.resume_approval(ApprovalResume(task_id="t1", approval_id="a1", approved=True))

        self.assertEqual(result.state, COMPLETE)
        self.assertEqual(worker.events("t1")[-1].payload["approval_id"], "a1")


if __name__ == "__main__":
    unittest.main()
