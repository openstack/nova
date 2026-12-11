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


class TestSchedulerShutdownWithConsumedMessage(
        integrated_helpers.ProviderUsageBaseTestCase):
    """Regression test for bug https://bugs.launchpad.net/nova/+bug/2169804

    During graceful shutdown the manager shutdown could happen before
    rpcserver.wait() had processed the messages the RPC server already
    consumed. If RPC thread executor is slow and pick message late, manager
    could see no in-progress task left and shutdown all its executors. When
    rpcserver.wait() finally dispatched it to the manager, it failed because
    the executors were already shutdown.
    """

    compute_driver = 'fake.SmallFakeDriver'

    def setUp(self):
        super().setUp()
        self._start_compute('host1')

    def _slow_dispatch(self, method):
        rpc_received = threading.Event()
        rpc_proceed = threading.Event()
        rpc_dispatched = threading.Event()
        self.addCleanup(rpc_proceed.set)
        real_dispatch = rpc_dispatcher.RPCDispatcher.dispatch

        def hold_dispatch(dispatcher, incoming):
            if incoming.message.get('method') != method:
                return real_dispatch(dispatcher, incoming)
            rpc_received.set()
            rpc_proceed.wait(timeout=60)
            try:
                return real_dispatch(dispatcher, incoming)
            finally:
                rpc_dispatched.set()

        self.useFixture(fixtures.MonkeyPatch(
            'oslo_messaging.rpc.dispatcher.RPCDispatcher.dispatch',
            hold_dispatch))
        return rpc_received, rpc_proceed, rpc_dispatched

    def _track_executors_shutdown(self, rpc_dispatched):
        executors_shutdown = threading.Event()
        dispatched_before_shutdown = []

        # NOTE: The real shutdown_all_executors() would shut down the
        # process-wide executors the conductor and compute services of this
        # test still need to build the server.
        def shutdown_all_executors():
            dispatched_before_shutdown.append(rpc_dispatched.is_set())
            executors_shutdown.set()

        self.useFixture(fixtures.MonkeyPatch(
            'nova.thread_pool_factory.shutdown_all_executors',
            shutdown_all_executors))
        return executors_shutdown, dispatched_before_shutdown

    def test_consumed_message_dispatched_before_executors_shutdown(self):
        rpc_received, rpc_proceed, rpc_dispatched = self._slow_dispatch(
            'select_destinations')
        executors_shutdown, dispatched_before_shutdown = (
            self._track_executors_shutdown(rpc_dispatched))
        graceful_shutdown_started = threading.Event()
        real_graceful_shutdown = (
            self.scheduler_service.manager.graceful_shutdown)

        def graceful_shutdown(timeout):
            graceful_shutdown_started.set()
            return real_graceful_shutdown(timeout)

        self.useFixture(fixtures.MockPatchObject(
            self.scheduler_service.manager, 'graceful_shutdown',
            graceful_shutdown))
        rpc_wait_started = threading.Event()
        rpcserver = self.scheduler_service.rpcserver
        real_wait = rpcserver.wait

        def wait():
            rpc_wait_started.set()
            return real_wait()

        self.useFixture(fixtures.MockPatchObject(rpcserver, 'wait', wait))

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
        self.addCleanup(rpc_proceed.set)

        # rpcserver.wait() blocks on the consumed message so neither the
        # manager graceful shutdown nor the executors shutdown can start.
        self.assertTrue(
            rpc_wait_started.wait(timeout=30),
            'Timed out waiting for the RPC server to be stopped')
        self.assertFalse(graceful_shutdown_started.is_set())
        self.assertFalse(executors_shutdown.is_set())

        rpc_proceed.set()
        stop_thread.join(timeout=60)
        self.assertFalse(
            stop_thread.is_alive(), 'Scheduler service did not stop')

        self.assertTrue(graceful_shutdown_started.is_set())
        self.assertEqual([True], dispatched_before_shutdown)
        self._wait_for_state_change(server, 'ACTIVE')
        self.assertNotIn(
            'Cannot create the cell_worker thread pool executor because '
            'shutdown has been started.',
            self.stdlog.logger.output)
