#    Licensed under the Apache License, Version 2.0 (the "License"); you may
#    not use this file except in compliance with the License. You may obtain
#    a copy of the License at
#
#         http://www.apache.org/licenses/LICENSE-2.0
#
#    Unless required by applicable law or agreed to in writing, software
#    distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
#    WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
#    License for the specific language governing permissions and limitations
#    under the License.

import datetime
import os

import fixtures
from lxml import etree
from oslo_utils.fixture import uuidsentinel as uuids

from nova import conf
from nova import context as nova_context
from nova.tests import fixtures as nova_fixtures
from nova.tests.functional.libvirt import base

CONF = conf.CONF


class TestStableRescueConfigDrive(base.ServersTestBase):
    """Regression test for bug #2156429

    When performing a stable device rescue of an instance with a config
    drive, disk.config.rescue is generated with the rescue password injected
    but the original disk.config is attached to the rescued guest instead,
    so the rescue password never reaches the guest.
    """
    microversion = '2.87'

    def setUp(self):
        super().setUp()
        self.ctxt = nova_context.get_admin_context()

        self.cinder = self.useFixture(nova_fixtures.CinderFixture(self))

        # The driver writes unrescue.xml to the instance directory
        self.useFixture(fixtures.MonkeyPatch(
            'nova.virt.libvirt.utils.get_instance_path',
            lambda *args, **kwargs: CONF.instances_path))

        timestamp = datetime.datetime(
            2021, 1, 2, 3, 4, 5, tzinfo=datetime.UTC)
        self.glance.create(self.ctxt, {
            'id': uuids.rescue_image,
            'name': 'rescue_image',
            'created_at': timestamp,
            'updated_at': timestamp,
            'deleted_at': None,
            'deleted': False,
            'status': 'active',
            'is_public': False,
            'container_format': 'bare',
            'disk_format': 'qcow2',
            'size': 74185822,
            'min_ram': 0,
            'min_disk': 0,
            'protected': False,
            'visibility': 'public',
            'tags': [],
            'properties': {
                'hw_rescue_bus': 'scsi',
                'hw_rescue_device': 'cdrom',
            },
        })

        self.start_compute()

    def _get_guest_disk_sources(self, server):
        conn = self.computes['compute1'].driver._host.get_connection()
        dom = conn.lookupByUUIDString(server['id'])
        xml = etree.fromstring(dom.XMLDesc(0))
        return [
            os.path.basename(source.get('file'))
            for source in xml.findall('./devices/disk/source')
            if source.get('file')
        ]

    def _stable_rescue(self, server):
        self.api.post_server_action(
            server['id'],
            {'rescue': {'rescue_image_ref': uuids.rescue_image,
                        'adminPass': 'MySecretPass'}})
        return self._wait_for_state_change(server, 'RESCUE')

    def _assert_rescue_config_drive(self, server):
        self.assertIn('disk.config', self._get_guest_disk_sources(server))

        server = self._stable_rescue(server)

        # FIXME(nmalo): This is bug #2156429. disk.config.rescue holds the
        # rescue password but the original disk.config is attached instead.
        disk_sources = self._get_guest_disk_sources(server)
        self.assertIn('disk.config', disk_sources)
        self.assertNotIn('disk.config.rescue', disk_sources)

    def _create_server_with_config_drive(self, config_drive=True, bfv=False):
        server_request = self._build_server(networks='none')
        if config_drive:
            server_request['config_drive'] = True
        if bfv:
            server_request.pop('imageRef')
            server_request['block_device_mapping_v2'] = [{
                'boot_index': 0,
                'uuid': nova_fixtures.CinderFixture.IMAGE_BACKED_VOL,
                'source_type': 'volume',
                'destination_type': 'volume'}]
        server = self.api.post_server({'server': server_request})
        return self._wait_for_state_change(server, 'ACTIVE')

    def test_stable_rescue_config_drive(self):
        server = self._create_server_with_config_drive()
        self._assert_rescue_config_drive(server)

    def test_stable_rescue_force_config_drive(self):
        self.flags(force_config_drive=True)
        server = self._create_server_with_config_drive(config_drive=False)
        self._assert_rescue_config_drive(server)

    def test_stable_rescue_config_drive_bfv(self):
        server = self._create_server_with_config_drive(bfv=True)
        self._assert_rescue_config_drive(server)
