"""Reviewer pass plumbing; these tests do not simulate a model."""

import pytest

from poolhouse import delegate_passes, delegate_review, delegate_store


def test_reviewer_pass_rejects_work_or_write_tools_before_model_admission(tmp_path):
    record = delegate_store.Delegate('review-run', '', 'board', 'review', str(tmp_path), 'model')
    for phase, tools in [('work', ('read',)), ('review', ('read', 'shell'))]:
        request = delegate_review.Pass(phase, 1, 'review', '', tools, 'read-only', None)
        with pytest.raises(ValueError, match='read-only review'):
            delegate_passes.review_once(record, request)
