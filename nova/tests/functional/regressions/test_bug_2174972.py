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
from unittest import mock

from nova import exception
from nova.tests.fixtures import libvirt as fakelibvirt
from nova.tests.functional import integrated_helpers
from nova.tests.functional.libvirt import base as libvirt_base


class TestLiveMigrationRolledBackInstanceState(
    libvirt_base.LibvirtMigrationMixin,
    libvirt_base.ServersTestBase,
    integrated_helpers.InstanceHelperMixin,
):
    """Regression test for bug 2174972.

    A live migration that fails after it started (the libvirt job ends
    FAILED, or CANCELLED when it is aborted) is rolled back by the libvirt
    driver's monitor: the instance keeps running on the source host and the
    migration is reported as 'failed' or 'cancelled'.

    Since change I22683ad5118796c6406f80d8726053afa84fff56 ("Collect result
    of _live_migration_operation") LibvirtDriver._live_migration() collects
    the result of the migration operation after the monitor returned. The
    error that migrateToURI3() raised for that same failure was raised again
    and reached ComputeManager._do_live_migration(), which then put the
    migration in 'error' and the instance in ERROR on top of the completed
    rollback.
    """

    microversion = 'latest'
    ADMIN_API = True

    def setUp(self):
        super().setUp()
        self.src_hostname = self.start_compute(hostname='src')
        self.dest_hostname = self.start_compute(hostname='dest')
        self.src = self.computes[self.src_hostname]
        self.dest = self.computes[self.dest_hostname]
        self.server = self._create_server(
            host=self.src_hostname, networks='none')

        # _do_live_migration() runs in the live migration executor of the
        # source compute. Wait until it returned before reading the end
        # state through the API: the instance and the migration were updated
        # by the rollback first and by the error handling of the manager
        # afterwards.
        self.live_migration_done = threading.Event()
        orig_do_live_migration = self.src.manager._do_live_migration

        def _do_live_migration(*args, **kwargs):
            try:
                return orig_do_live_migration(*args, **kwargs)
            finally:
                self.live_migration_done.set()

        patcher = mock.patch.object(
            self.src.manager, '_do_live_migration',
            side_effect=_do_live_migration)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.migrate_called = False
        self.job_type = None

    def _migrate_stub(self, domain, destination, params, flags):
        """Fail the migration after it started.

        Like libvirt does when the destination refuses the migration
        connection or when the job is aborted: the job ends as
        self.job_type and migrateToURI3() raises.
        """
        self.migrate_called = True
        conn = self.src.driver._host.get_connection()
        dom = conn.lookupByUUIDString(self.server['id'])
        if self.job_type == fakelibvirt.VIR_DOMAIN_JOB_CANCELLED:
            dom._job_type = fakelibvirt.VIR_DOMAIN_JOB_CANCELLED
            msg = "operation aborted: job 'migration out' canceled by client"
        else:
            dom.fail_job()
            msg = ("unable to connect to server at 'dest:49152': "
                   "Connection refused")
        raise fakelibvirt.make_libvirtError(
            fakelibvirt.libvirtError, msg,
            error_code=fakelibvirt.VIR_ERR_SYSTEM_ERROR,
            error_domain=fakelibvirt.VIR_FROM_QEMU)

    def _live_migrate(self):
        self.api.post_server_action(
            self.server['id'],
            {'os-migrateLive': {'host': self.dest_hostname,
                                'block_migration': 'auto'}})
        self.assertTrue(
            self.live_migration_done.wait(timeout=60),
            '_do_live_migration() did not return')
        server = self.api.get_server(self.server['id'])
        migration = self.api.api_get(
            '/os-migrations?instance_uuid=%s' % self.server['id']
        ).body['migrations'][-1]
        return server, migration

    def _assert_rolled_back(self, server, migration, migration_status):
        # The instance never left the source host and is still running there
        self.assertEqual(self.src_hostname, server['OS-EXT-SRV-ATTR:host'])
        conn = self.src.driver._host.get_connection()
        self.assertIsNotNone(conn.lookupByUUIDString(self.server['id']))
        self.assertEqual(migration_status, migration['status'])
        self.assertEqual('ACTIVE', server['status'])
        self.assertIsNone(server['OS-EXT-STS:task_state'])

    def test_live_migration_job_failed(self):
        """The migration connection to the destination is refused, the job
        is FAILED and the monitor rolls the migration back.
        """
        self.job_type = fakelibvirt.VIR_DOMAIN_JOB_FAILED
        server, migration = self._live_migrate()
        self.assertTrue(self.migrate_called)
        self._assert_rolled_back(server, migration, 'failed')

    def test_live_migration_job_cancelled(self):
        """The migration is aborted (live-migration-abort, or
        [libvirt]live_migration_timeout_action = abort), the job is
        CANCELLED and the monitor rolls the migration back.
        """
        self.job_type = fakelibvirt.VIR_DOMAIN_JOB_CANCELLED
        server, migration = self._live_migrate()
        self.assertTrue(self.migrate_called)
        self._assert_rolled_back(server, migration, 'cancelled')

    def test_live_migration_refused_before_start(self):
        """pre_live_migration() fails on the destination: the driver's
        live_migration() is never called and the manager rolls back. This
        path is not affected by the change mentioned above.
        """
        with mock.patch.object(
            self.dest.manager, 'pre_live_migration',
            side_effect=exception.DestinationDiskExists(path='/fake/instance'),
        ):
            server, migration = self._live_migrate()
        self.assertFalse(self.migrate_called)
        self._assert_rolled_back(server, migration, 'failed')
