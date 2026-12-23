from unittest.mock import Mock

import pytest

from app import service


def test_cancel_waits_for_provider(monkeypatch):
    backend, finish = Mock(), Mock()
    monkeypatch.setattr(service, 'client', lambda ep: backend)
    monkeypatch.setattr(service, '_finish', finish)
    backend.cancel.side_effect = [service.RunPodError('offline'), None, None]
    backend.status.side_effect = [{'status': s} for s in ('IN_QUEUE', 'IN_QUEUE', 'CANCELLED')]
    job = dict(id='test', runpod_id='remote', cancel_requested=1, gpu=None)
    service.poll(job)
    service.poll(job)
    finish.assert_not_called()
    service.poll(job)
    assert finish.call_args.args[1] == 'cancelled'


def test_queued_cancel_does_not_race_dispatch(monkeypatch):
    update = Mock()
    monkeypatch.setattr(service.db, 'update_job', update)
    assert service.request_cancel(dict(id='j', status='queued', runpod_id=None)) == 'cancelling'
    update.assert_called_once_with('j', cancel_requested=1)


@pytest.mark.parametrize('error,status', [(None, 'cancelled'), ('melewati batas biaya $0.50 per job', 'failed')])
def test_cancelled_keeps_cost_and_reason(monkeypatch, error, status):
    backend, finish = Mock(), Mock()
    monkeypatch.setattr(service, 'client', lambda ep: backend)
    monkeypatch.setattr(service, '_finish', finish)
    backend.status.return_value = {'status': 'CANCELLED'}
    service.poll(dict(id='j', runpod_id='r', cancel_requested=1, gpu=None, exec_s=20.0, error=error))
    assert finish.call_args.args[1] == status
    assert finish.call_args.kwargs['cost_usd'] > 0 and finish.call_args.kwargs['exec_s'] == 20.0
