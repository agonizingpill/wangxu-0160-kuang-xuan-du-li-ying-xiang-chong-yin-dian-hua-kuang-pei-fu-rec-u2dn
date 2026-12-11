-- 柜台样框配对：每张客单只摆一对可比样框，并把当时报价冻结在原单上。
CREATE TABLE sample_pairings (
    order_ref TEXT PRIMARY KEY CHECK(length(order_ref) BETWEEN 1 AND 80),
    fitting_ref TEXT NOT NULL CHECK(length(fitting_ref) BETWEEN 1 AND 80),
    fitting_revision INTEGER NOT NULL CHECK(fitting_revision > 0),
    left_ref TEXT NOT NULL CHECK(length(left_ref) BETWEEN 1 AND 80),
    right_ref TEXT NOT NULL CHECK(length(right_ref) BETWEEN 1 AND 80),
    left_revision INTEGER NOT NULL CHECK(left_revision > 0),
    right_revision INTEGER NOT NULL CHECK(right_revision > 0),
    left_sku TEXT NOT NULL CHECK(length(left_sku) BETWEEN 1 AND 400),
    right_sku TEXT NOT NULL CHECK(length(right_sku) BETWEEN 1 AND 400),
    left_finish TEXT NOT NULL CHECK(length(left_finish) BETWEEN 1 AND 400),
    right_finish TEXT NOT NULL CHECK(length(right_finish) BETWEEN 1 AND 400),
    left_price_cents INTEGER NOT NULL CHECK(left_price_cents BETWEEN 1 AND 1000000),
    right_price_cents INTEGER NOT NULL CHECK(right_price_cents BETWEEN 1 AND 1000000),
    question TEXT NOT NULL CHECK(question IN ('color','price')),
    shown_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK(left_ref < right_ref),
    CHECK(
        (question='color' AND left_price_cents=right_price_cents AND left_finish<>right_finish)
        OR (question='price' AND left_finish=right_finish AND left_price_cents<>right_price_cents)
    )
);
CREATE INDEX sample_pairings_by_frame ON sample_pairings (left_ref, right_ref);
CREATE INDEX sample_pairings_by_question ON sample_pairings (question, order_ref);

-- 没有客单号的临时试摆也要计入上台次数，才能保持四款均衡。
CREATE TABLE sample_showings (
    id INTEGER PRIMARY KEY,
    order_ref TEXT,
    frame_ref TEXT NOT NULL CHECK(length(frame_ref) BETWEEN 1 AND 80),
    question TEXT NOT NULL CHECK(question IN ('color','price')),
    shown_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX sample_showings_by_frame ON sample_showings (frame_ref);

-- 上台次数与问题类型的滚动计数：推荐只需读这张小表，不用扫全部历史。
CREATE TABLE sample_tally (
    frame_ref TEXT PRIMARY KEY,
    appearances INTEGER NOT NULL DEFAULT 0 CHECK(appearances >= 0)
);
CREATE TABLE sample_question_tally (
    question TEXT PRIMARY KEY CHECK(question IN ('color','price')),
    asked INTEGER NOT NULL DEFAULT 0 CHECK(asked >= 0)
);

-- 一个客单最终只认一次选择；重试读回同一条，不会重复计票。
CREATE TABLE sample_choices (
    order_ref TEXT PRIMARY KEY REFERENCES sample_pairings(order_ref),
    frame_ref TEXT NOT NULL CHECK(length(frame_ref) BETWEEN 1 AND 80),
    price_cents INTEGER NOT NULL CHECK(price_cents BETWEEN 1 AND 1000000),
    recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
