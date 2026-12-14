-- 群组维度掌握度聚合（app 层：按 group/course/knowledge_point 汇总组员的掌握度）
CREATE OR REPLACE VIEW app.v_group_mastery AS
SELECT gc.group_id,
       g.name AS group_name,
       gc.course_id,
       c.code AS course_code,
       c.name AS course_name,
       kp.id AS knowledge_point_id,
       kp.name AS knowledge_point,
       count(DISTINCT km.user_id) AS rated_members,
       sum(km.sample_count) AS sample_count,
       round(avg(km.score)::numeric, 1) AS average_score,
       min(km.score) AS min_score,
       max(km.score) AS max_score
FROM app.group_courses gc
JOIN app.study_groups g ON g.id = gc.group_id
JOIN app.courses c ON c.id = gc.course_id
JOIN app.knowledge_points kp ON kp.course_id = gc.course_id
LEFT JOIN app.knowledge_mastery km
       ON km.knowledge_point_id = kp.id
      AND km.course_id = gc.course_id
      AND EXISTS (
          SELECT 1 FROM app.group_members gm
           WHERE gm.group_id = gc.group_id AND gm.user_id = km.user_id
      )
GROUP BY gc.group_id, g.name, gc.course_id, c.code, c.name, kp.id, kp.name;

-- 当前用户所在群组的掌握度（只看聚合，不暴露个人分数）
CREATE OR REPLACE VIEW t2s.v_my_group_mastery WITH (security_barrier = true) AS
WITH me AS (
    SELECT nullif(current_setting('app.user_id', true), '')::bigint AS uid
)
SELECT m.group_id,
       m.group_name,
       m.course_id,
       m.course_code,
       m.course_name,
       m.knowledge_point_id,
       m.knowledge_point,
       m.rated_members,
       m.sample_count,
       m.average_score,
       m.min_score,
       m.max_score
FROM app.v_group_mastery m
CROSS JOIN me
WHERE app.is_group_member(m.group_id, me.uid);

-- 增量升级时角色已存在。全新安装由 roles.sql 统一授权。
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ls_app') THEN
        GRANT SELECT ON app.v_group_mastery TO ls_app;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 't2s_reader') THEN
        GRANT SELECT ON t2s.v_my_group_mastery TO t2s_reader;
    END IF;
END;
$$;
