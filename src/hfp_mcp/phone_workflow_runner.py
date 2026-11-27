"""Native Hermes no-agent phone script. Stdout is delivered by Hermes only."""
import asyncio
import os
import time
from .hermes_api import HermesAPI
from .routing import RoutingConfig
from .management_gate import ManagementDisabled, admission, require_enabled
from .lifecycle_guard import managed_action


def main(callback_id, endpoint_name):
    run_script(execute(callback_id, endpoint_name), callback_id, endpoint_name)


def run_script(operation, callback_id, endpoint_name):
    try:
        try:
            require_enabled()
            _require_request_enabled(callback_id)
        except ManagementDisabled:
            operation.close()  # the coroutine has not started; avoid a leaked-coroutine warning
            return
        asyncio.run(operation)
    except ManagementDisabled:
        return  # Lifecycle suppression must never become a delivered error message.
    except Exception as exc:
        _report_script_error(exc, callback_id, endpoint_name)


@managed_action(quiet=True)
def _report_script_error(exc, callback_id, endpoint_name):
    # A failed request releases its admission fence before this fallback runs.
    # Check again so a concurrent disable cannot turn suppression into delivery.
    _require_request_enabled(callback_id)
    message_enabled = True
    try:
        from hermes_constants import get_hermes_home
        from pathlib import Path
        from .phone_workflows import WorkflowStore
        config = RoutingConfig.load()
        store = WorkflowStore(Path(get_hermes_home()) / 'hfp-phone/workflows.sqlite3', config.endpoints[endpoint_name].profile)
        try:
            with store.lock, store.db:
                row = store.get(callback_id)
                require_enabled(row)
                row['last_script_error'] = {'type': type(exc).__name__, 'detail': str(exc), 'at': time.time()}
                store.save(row)
                message_enabled = (row.get('delivery_plan') or {}).get('mode') != 'call'
        finally:
            store.close()
    except ManagementDisabled:
        return
    except Exception:
        pass
    if message_enabled:
        print("I couldn't confirm the callback's status. Please check it before requesting another call.")


@managed_action
async def execute(callback_id, endpoint_name):
    execution_id = os.environ.get('_HERMES_CRON_EXTERNAL_WORKER')
    if not execution_id:
        raise PermissionError('phone scripts require a native Hermes execution')
    from cron.executions import get_execution
    execution = get_execution(execution_id)
    if not execution or execution.get('status') != 'running':
        raise PermissionError('native execution unavailable')
    from cron.scheduler_script import _get_script_timeout
    api = HermesAPI(RoutingConfig.load().endpoints[endpoint_name])
    script_budget = _get_script_timeout()
    if script_budget <= 150:
        await api.close()
        raise RuntimeError('native script timeout must exceed 150 seconds for bounded phone outcomes')
    observation_seconds = min(1800, script_budget - 150)
    deadline = time.monotonic() + observation_seconds + 120
    try:
        response = await api.request('POST', 'v1/hfp/workflows/' + callback_id + '/execute', bridge=True,
                                     json={'job_id': execution['job_id'], 'execution_id': execution_id, 'observation_seconds': observation_seconds})
        attempt_id = response['attempt_id']
        while time.monotonic() < deadline:
            result = await api.request('POST', 'v1/hfp/workflows/' + callback_id + '/report', bridge=True,
                                       json={'attempt_id': attempt_id, 'execution_id': execution_id})
            if result.get('ready'):
                if result.get('report'):
                    print(result['report'])
                return
            await asyncio.sleep(1)
        # The outcome is durable. A timeout must not invent a retry or duplicate notification.
        raise TimeoutError('phone observation/report is still pending; inspect the request')
    finally:
        await api.close()


def report_main(callback_id, endpoint_name, attempt_id):
    run_script(report_only(callback_id, endpoint_name, attempt_id), callback_id, endpoint_name)


def notification_main(callback_id, endpoint_name):
    run_script(notify(callback_id, endpoint_name), callback_id, endpoint_name)


@managed_action
async def notify(callback_id, endpoint_name):
    execution_id = os.environ.get('_HERMES_CRON_EXTERNAL_WORKER')
    if not execution_id:
        raise PermissionError('reminder requires native Hermes execution')
    from cron.executions import get_execution
    execution = get_execution(execution_id)
    if not execution or execution.get('status') != 'running':
        raise PermissionError('native reminder execution unavailable')
    api = HermesAPI(RoutingConfig.load().endpoints[endpoint_name])
    try:
        result = await api.request('POST', 'v1/hfp/workflows/' + callback_id + '/notification', bridge=True,
            json={'job_id': execution['job_id'], 'execution_id': execution_id})
        if result.get('ready') and result.get('report'):
            print(result['report'])
    finally:
        await api.close()


@managed_action
async def report_only(callback_id, endpoint_name, attempt_id):
    execution_id = os.environ.get('_HERMES_CRON_EXTERNAL_WORKER')
    if not execution_id:
        raise PermissionError('report requires native Hermes execution')
    api = HermesAPI(RoutingConfig.load().endpoints[endpoint_name])
    try:
        result = await api.request('POST', 'v1/hfp/workflows/' + callback_id + '/report', bridge=True,
                                   json={'attempt_id': attempt_id, 'execution_id': execution_id})
        if result.get('ready') and result.get('report'):
            print(result['report'])
    finally:
        await api.close()


def message_main(message):
    """A native no-agent message obeys the same durable management gate."""
    try:
        with admission():
            if not os.environ.get('_HERMES_CRON_EXTERNAL_WORKER'):
                raise PermissionError('reminder requires a native Hermes execution')
            print(message)
    except ManagementDisabled:
        return


def _require_request_enabled(callback_id):
    """Observe retained retirement without creating/migrating an HFP store."""
    from pathlib import Path
    import json
    import sqlite3
    try:
        from hermes_constants import get_hermes_home
    except ImportError:
        return  # Source-only tests and older standalone wrappers.
    path = Path(get_hermes_home()) / 'hfp-phone/workflows.sqlite3'
    if not path.is_file():
        return
    try:
        with sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True) as db:
            saved = db.execute('SELECT data FROM phone_workflows WHERE id=?', (callback_id,)).fetchone()
        if saved:
            require_enabled(json.loads(saved[0]))
    except (OSError, sqlite3.Error, ValueError):
        raise ManagementDisabled('Saved phone lifecycle authority is unavailable') from None
