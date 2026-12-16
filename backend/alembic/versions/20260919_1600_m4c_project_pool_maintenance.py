"""m4c 项目池可维护与角色重定位（V0.3，契约 1.6）

Revision ID: e5f6a7b8c9d0
Revises: d4e5f6a7b8c9
Create Date: 2026-09-19 16:00:00.000000

变更内容（PRD m4c V0.3，D99~D111）：
1. projects 表新增 geography_anchors / entity_anchors（JSON，nullable）
   —— 锚点入库，GET /api/ingest/projects 改读库（不再读文件）
2. projects 表新增 stage（枚举 nullable）—— 项目阶段
3. projects 表新增 description（Text nullable）—— 项目简述
4. 新增 region 表（单行：name + streets JSON）—— 区域名与街道入库
5. opportunities 表新增 project_id（FK projects.id，nullable，ondelete SET NULL）
   —— 商机轻量关联项目池（D109）
6. 存量数据迁移：从 profile 文件回填锚点到现有 projects 行 + 初始化 region 表
"""

from alembic import op
import sqlalchemy as sa
import json
from pathlib import Path

# revision identifiers, used by Alembic.
revision: str = 'e5f6a7b8c9d0'
down_revision: str | None = 'd4e5f6a7b8c9'
branch_labels: str | None = None
depends_on: str | None = None


def _load_seed_for_backfill() -> dict | None:
    """读取镜像内默认 profile 用于存量回填（best-effort，失败则跳过）。"""
    path = Path(__file__).resolve().parent.parent.parent / "region" / "projects.seed.json"
    if path.is_file():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return None
    return None


def upgrade() -> None:
    # --- 1. projects 表新增列 ---
    op.add_column('projects', sa.Column('geography_anchors', sa.JSON(), nullable=True, comment='地理锚点（V0.3入库）'))
    op.add_column('projects', sa.Column('entity_anchors', sa.JSON(), nullable=True, comment='主体锚点（V0.3入库）'))
    op.add_column('projects', sa.Column('stage', sa.String(20), nullable=True, comment='项目阶段: planning/filing/construction/completed/operation'))
    op.add_column('projects', sa.Column('description', sa.Text(), nullable=True, comment='项目简述'))

    # --- 2. region 表（单行，应用层约束 id=1） ---
    op.create_table(
        'region',
        sa.Column('id', sa.Integer, primary_key=True, server_default=sa.text('1')),
        sa.Column('name', sa.String(100), nullable=False, comment='区域名称'),
        sa.Column('streets', sa.JSON(), nullable=True, comment='街道白名单列表'),
        sa.Column('created_at', sa.DateTime, nullable=False, server_default=sa.func.now()),
        sa.Column('updated_at', sa.DateTime, nullable=False, server_default=sa.func.now()),
    )
    # 插入初始行
    op.execute("INSERT INTO region (id, name, streets, updated_at) VALUES (1, '示范新区', '[]', datetime('now'))")

    # --- 3. opportunities 表新增 project_id（SQLite 需 batch mode 加 FK） ---
    op.add_column('opportunities', sa.Column('project_id', sa.String(50), nullable=True, index=True, comment='关联项目池（D109轻量关联）'))
    with op.batch_alter_table('opportunities') as batch_op:
        batch_op.create_foreign_key('fk_opportunities_project_id', 'projects', ['project_id'], ['id'], ondelete='SET NULL')

    # --- 4. 存量数据迁移：从 profile 回填锚点 + 初始化 region ---
    seed = _load_seed_for_backfill()
    if seed and isinstance(seed.get('projects'), list):
        bind = op.get_bind()
        for item in seed['projects']:
            pid = item.get('id')
            if not pid:
                continue
            geo = json.dumps(item.get('geography_anchors') or [])
            ent = json.dumps(item.get('entity_anchors') or [])
            bind.execute(
                sa.text('UPDATE projects SET geography_anchors = :geo, entity_anchors = :ent WHERE id = :pid AND geography_anchors IS NULL'),
                {'geo': geo, 'ent': ent, 'pid': pid},
            )
        region_data = seed.get('region') or {}
        bind.execute(
            sa.text("UPDATE region SET name = :name, streets = :streets WHERE id = 1"),
            {'name': region_data.get('name', '示范新区'), 'streets': json.dumps(region_data.get('streets') or [])},
        )


def downgrade() -> None:
    with op.batch_alter_table('opportunities') as batch_op:
        batch_op.drop_constraint('fk_opportunities_project_id', type_='foreignkey')
    op.drop_column('opportunities', 'project_id')
    op.drop_table('region')
    op.drop_column('projects', 'description')
    op.drop_column('projects', 'stage')
    op.drop_column('projects', 'entity_anchors')
    op.drop_column('projects', 'geography_anchors')
