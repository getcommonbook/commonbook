-- SPDX-License-Identifier: AGPL-3.0-or-later
-- The schema is created by the application (commonbook.db.store.Store.ensure), which also pins the
-- embedding model and dimension. This file only enables pgvector at first start.
CREATE EXTENSION IF NOT EXISTS vector;
