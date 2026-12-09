-- 发出去的答复留档：已报旅客的结果与当时依据只增不改
CREATE TABLE ferry_inquiry_replies (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    inquiry_id bigint NOT NULL REFERENCES ferry_inquiries(id),
    parser_version text NOT NULL,
    reply jsonb NOT NULL,
    basis jsonb NOT NULL,
    replied_by bigint NOT NULL REFERENCES users(id),
    replied_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ferry_inquiry_replies_inquiry ON ferry_inquiry_replies (inquiry_id, id);

-- 补救单：交班前把受影响的已登记问句从原话重算到可回读的结果
CREATE TABLE ferry_remediations (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    title text NOT NULL,
    reason text NOT NULL,
    parser_version text NOT NULL,
    state text NOT NULL DEFAULT 'queued' CHECK (state IN ('queued', 'running', 'done')),
    candidate_ids jsonb NOT NULL,
    processed integer NOT NULL DEFAULT 0,
    created_by bigint NOT NULL REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz,
    CHECK ((state = 'done') = (completed_at IS NOT NULL))
);

-- 补救单明细：主键保证重跑与断点接续不重复留答复
CREATE TABLE ferry_remediation_items (
    remediation_id bigint NOT NULL REFERENCES ferry_remediations(id),
    inquiry_id bigint NOT NULL REFERENCES ferry_inquiries(id),
    prior_state text NOT NULL,
    prior_interpretation jsonb,
    prior_sailings jsonb NOT NULL,
    had_reply boolean NOT NULL,
    prior_reply jsonb,
    action text NOT NULL CHECK (action IN ('callback', 'refresh', 'kept')),
    current jsonb NOT NULL,
    processed_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (remediation_id, inquiry_id)
);

-- 余位更正按源时刻生效，晚到的旧记录只留档不改写
ALTER TABLE ferry_sailings ADD COLUMN capacity_recorded_at timestamptz;

CREATE TABLE ferry_capacity_reports (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    sailing_code text NOT NULL REFERENCES ferry_sailings(code),
    passenger_space smallint NOT NULL CHECK (passenger_space >= 0),
    cycle_space smallint NOT NULL CHECK (cycle_space >= 0),
    car_space smallint NOT NULL CHECK (car_space >= 0),
    recorded_at timestamptz NOT NULL,
    applied boolean NOT NULL,
    received_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ferry_capacity_reports_sailing ON ferry_capacity_reports (sailing_code, id);
