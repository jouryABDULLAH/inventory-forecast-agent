import logging

from ui.logs import BUFFER, LogBuffer, attach_logs, detach_logs


def test_buffer_is_bounded_single_line_and_cursor_based():
    buffer = LogBuffer(capacity=2)
    for i in range(3):
        buffer.handle(logging.LogRecord('src.graph', logging.INFO, '', 0,
                                        'step %s\nfinished', (i,), None))
    result = buffer.snapshot()
    assert [e['id'] for e in result['entries']] == [2, 3]
    assert result['entries'][-1]['message'] == 'step 2 finished'
    assert buffer.snapshot(2)['entries'] == [result['entries'][-1]]
    assert buffer.snapshot(3)['entries'] == []
    assert buffer.snapshot(20)['reset'] is True


def test_attach_is_idempotent_and_preserves_existing_handlers():
    logger = logging.getLogger('src')
    existing = list(logger.handlers)
    try:
        attach_logs()
        attach_logs()
        assert logger.handlers.count(BUFFER) == 1
        assert all(handler in logger.handlers for handler in existing)
    finally:
        detach_logs()
