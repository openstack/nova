# Licensed under the Apache License, Version 2.0 (the "License"); you may
# not use this file except in compliance with the License. You may obtain
# a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
# License for the specific language governing permissions and limitations
# under the License.

import threading

import fixtures
from oslo_messaging.rpc import dispatcher as rpc_dispatcher

from nova.tests.functional import integrated_helpers
from nova import thread_pool_factory


class TestSchedulerShutdownWithConsumedMessage(
        integrated_helpers.ProviderUsageBaseTestCase):
    """Regression test for bug https://bugs.launchpad.net/nova/+bug/2169804

    During graceful shutdown the manager shutdown can happen before
    rpcserver.wait() has processed the messages the RPC server already
    consumed. If RPC thread executor is slow and pick message late and manager
    can see no in-progress task left and it shutdown its all executors. When
    rpcserver.wait() finally dispatches it to the manager, it fails because
    the executors are already shutdown.
    """

    compute_driver = 'fake.SmallFakeDriver'
    CAST_AS_CALL = False

    def setUp(self):
        super().setUp()
        self._start_compute('host1')

    def _slow_dispatch(self, method):
        rpc_received = threading.Event()
        rpc_proceed = threading.Event()
        self.addCleanup(rpc_proceed.set)
        real_dispatch = rpc_dispatcher.RPCDispatcher.dispatch

        def hold_dispatch(dispatcher, incoming):
            if incoming.message.get('method') == method:
                rpc_received.set()
                rpc_proceed.wait(timeout=60)
            return real_dispatch(dispatcher, incoming)

        self.useFixture(fixtures.MonkeyPatch(
            'oslo_messaging.rpc.dispatcher.RPCDispatcher.dispatch',
            hold_dispatch))
        return rpc_received, rpc_proceed

    def _track_executors_shutdown(self):
        executors_shutdown = threading.Event()

        def shutdown_all_executors():
            thread_pool_factory.FACTORY.shutdown_all()
            executors_shutdown.set()

        self.useFixture(fixtures.MonkeyPatch(
            'nova.thread_pool_factory.shutdown_all_executors',
            shutdown_all_executors))
        # FACTORY is process-wide so do not leave it marked as shutdown for
        # the other tests.
        self.addCleanup(
            setattr, thread_pool_factory.FACTORY, '_shutdown', False)
        return executors_shutdown

    def test_consumed_message_fails_after_executors_shutdown(self):
        rpc_received, rpc_proceed = self._slow_dispatch('select_destinations')
        executors_shutdown = self._track_executors_shutdown()

        server = self._create_server(
            networks='none', expected_state='BUILD')

        # The scheduler RPC server has consumed select_destinations but the
        # message has not reached the manager yet.
        self.assertTrue(
            rpc_received.wait(timeout=30),
            'Timed out waiting for select_destinations to be consumed')

        stop_thread = threading.Thread(target=self.scheduler_service.stop)
        stop_thread.start()
        self.addCleanup(stop_thread.join, 60)

        # The RPC server did not yet sent message to manager. manager see
        # no in-progress task and graceful_shutdown() does not wait for it and
        # shuts down the executors.
        self.assertEqual(
            {}, self.scheduler_service.manager._in_progress_tasks)

        self.assertTrue(
            executors_shutdown.wait(timeout=30),
            'Timed out waiting for the executors to be shutdown')

        # After manager graceful_shutdown is completed, rpcserver.wait() now
        # dispatches the consumed message to the manager.
        rpc_proceed.set()
        stop_thread.join(timeout=60)
        self.assertFalse(
            stop_thread.is_alive(), 'Scheduler service did not stop')
        # FACTORY is process-wide so do not leave it marked as shutdown for
        # the other tests.
        thread_pool_factory.FACTORY._shutdown = False

        # This is bug 2169804. select_destinations fails because the executors
        # are shutdown and server goes to ERROR.
        server = self._wait_for_state_change(server, 'ERROR')
        self.assertIn(
            'Cannot create the cell_worker thread pool executor because '
            'shutdown has been started.',
            self.stdlog.logger.output)
