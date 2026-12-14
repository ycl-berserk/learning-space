-- 先修边属于课程，两个端点必须是该课程的知识点。
CREATE UNIQUE INDEX IF NOT EXISTS knowledge_points_course_id_id_idx
    ON app.knowledge_points (course_id, id);

CREATE TABLE IF NOT EXISTS app.knowledge_point_edges (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    course_id bigint NOT NULL,
    from_point_id bigint NOT NULL,
    to_point_id bigint NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT knowledge_point_edges_no_self CHECK (from_point_id <> to_point_id),
    CONSTRAINT knowledge_point_edges_pair_unique UNIQUE (course_id, from_point_id, to_point_id),
    FOREIGN KEY (course_id, from_point_id)
        REFERENCES app.knowledge_points (course_id, id) ON DELETE CASCADE,
    FOREIGN KEY (course_id, to_point_id)
        REFERENCES app.knowledge_points (course_id, id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS knowledge_point_edges_to_idx
    ON app.knowledge_point_edges (course_id, to_point_id);

CREATE OR REPLACE FUNCTION app.check_knowledge_point_edge() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    replaced_id bigint;
BEGIN
    -- 串行化同一课程的先修关系写入，避免并发添加两条边形成环。
    PERFORM pg_advisory_xact_lock(
        hashtextextended('knowledge_point_edges:' || NEW.course_id, 0)
    );
    IF TG_OP = 'UPDATE' THEN
        replaced_id := OLD.id;
    END IF;
    IF EXISTS (
        WITH RECURSIVE reachable(point_id) AS (
            SELECT NEW.to_point_id
            UNION
            SELECT e.to_point_id
            FROM app.knowledge_point_edges e
            JOIN reachable r ON r.point_id = e.from_point_id
            WHERE e.course_id = NEW.course_id AND e.id IS DISTINCT FROM replaced_id
        )
        SELECT 1 FROM reachable WHERE point_id = NEW.from_point_id
    ) THEN
        RAISE EXCEPTION 'knowledge point prerequisite would create a cycle'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_knowledge_point_edges_dag ON app.knowledge_point_edges;
CREATE TRIGGER trg_knowledge_point_edges_dag
    BEFORE INSERT OR UPDATE OF course_id, from_point_id, to_point_id ON app.knowledge_point_edges
    FOR EACH ROW EXECUTE FUNCTION app.check_knowledge_point_edge();

-- 只迁移两个端点都曾用于同一课程、且该课程已有对应知识点的旧关系。
-- 旧标签关系原样保留。跨用户同名知识点合并后若形成环，跳过冲突的旧边。
DO $$
DECLARE
    edge record;
BEGIN
    FOR edge IN
        WITH tag_courses AS (
            SELECT ct.tag_id, v.course_id
            FROM app.conversation_tags ct
            JOIN app.conversations v ON v.id = ct.conversation_id
            WHERE v.course_id IS NOT NULL
            UNION
            SELECT ct.tag_id, kp.course_id
            FROM app.conversation_tags ct
            JOIN app.tags tag ON tag.id = ct.tag_id
            JOIN app.conversations v ON v.id = ct.conversation_id
            JOIN app.conversation_knowledge_points ck ON ck.conversation_id = v.id
            JOIN app.knowledge_points kp ON kp.id = ck.knowledge_point_id
                AND lower(btrim(kp.name)) = lower(btrim(tag.name))
            WHERE v.course_id IS NULL
        )
        SELECT e.id, f.course_id, f.id AS from_point_id, t.id AS to_point_id
        FROM app.tag_edges e
        JOIN tag_courses fc ON fc.tag_id = e.from_tag_id
        JOIN tag_courses tc ON tc.tag_id = e.to_tag_id AND tc.course_id = fc.course_id
        JOIN app.tags ft ON ft.id = fc.tag_id
        JOIN app.tags tt ON tt.id = tc.tag_id
        JOIN app.course_members cm ON cm.course_id = fc.course_id
            AND cm.user_id = ft.owner_id AND cm.role IN ('owner', 'editor')
        JOIN app.knowledge_points f ON f.course_id = fc.course_id
            AND lower(btrim(f.name)) = lower(btrim(ft.name))
        JOIN app.knowledge_points t ON t.course_id = fc.course_id
            AND lower(btrim(t.name)) = lower(btrim(tt.name))
        ORDER BY e.id, f.course_id
    LOOP
        BEGIN
            INSERT INTO app.knowledge_point_edges (course_id, from_point_id, to_point_id)
            VALUES (edge.course_id, edge.from_point_id, edge.to_point_id)
            ON CONFLICT DO NOTHING;
        EXCEPTION WHEN check_violation THEN
            RAISE NOTICE '旧标签边 % 在课程 % 中无法无环迁移', edge.id, edge.course_id;
        END;
    END LOOP;
END;
$$;

CREATE OR REPLACE VIEW t2s.v_my_knowledge_point_edges WITH (security_barrier = true) AS
SELECT e.id AS edge_id, e.course_id, c.code AS course_code,
       f.id AS prerequisite_point_id, f.name AS prerequisite_point,
       t.id AS point_id, t.name AS point_name, e.created_at
FROM app.knowledge_point_edges e
JOIN app.courses c ON c.id = e.course_id
JOIN app.knowledge_points f ON f.id = e.from_point_id
JOIN app.knowledge_points t ON t.id = e.to_point_id
WHERE app.can_read_course(e.course_id, nullif(current_setting('app.user_id', true), '')::bigint);

CREATE OR REPLACE VIEW t2s.v_my_knowledge_point_prerequisites WITH (security_barrier = true) AS
WITH RECURSIVE visible_edges AS (
    SELECT * FROM t2s.v_my_knowledge_point_edges
), walk(course_id, course_code, point_id, point_name, prerequisite_point_id,
        prerequisite_point, depth) AS (
    SELECT course_id, course_code, point_id, point_name, prerequisite_point_id,
           prerequisite_point, 1
    FROM visible_edges
    UNION
    SELECT w.course_id, w.course_code, w.point_id, w.point_name, e.prerequisite_point_id,
           e.prerequisite_point, w.depth + 1
    FROM walk w
    JOIN visible_edges e ON e.course_id = w.course_id AND e.point_id = w.prerequisite_point_id
)
SELECT course_id, course_code, point_id, point_name, prerequisite_point_id,
       prerequisite_point, min(depth)::int AS depth
FROM walk
GROUP BY course_id, course_code, point_id, point_name, prerequisite_point_id, prerequisite_point;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ls_app') THEN
        GRANT SELECT, INSERT, UPDATE, DELETE ON app.knowledge_point_edges TO ls_app;
        GRANT USAGE, SELECT ON SEQUENCE app.knowledge_point_edges_id_seq TO ls_app;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 't2s_reader') THEN
        GRANT SELECT ON t2s.v_my_knowledge_point_edges,
                        t2s.v_my_knowledge_point_prerequisites TO t2s_reader;
    END IF;
END;
$$;
