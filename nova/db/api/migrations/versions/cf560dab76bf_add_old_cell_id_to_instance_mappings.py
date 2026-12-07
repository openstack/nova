# Licensed under the Apache License, Version 2.0 (the "License"); you may
# not use this file except in compliance with the License. You may obtain
# a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
# License for the specific language governing permissions and limitations
# under the License.

"""add old_cell_id to instance_mappings

Revision ID: cf560dab76bf
Revises: cdeec0c85668
Create Date: 2026-09-18 12:05:17.905827
"""

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'cf560dab76bf'
down_revision = 'cdeec0c85668'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('instance_mappings', schema=None) as batch_op:
        batch_op.add_column(
            sa.Column('old_cell_id', sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            'fk_instance_mappings_old_cell_id',
            'cell_mappings', ['old_cell_id'], ['id'])
