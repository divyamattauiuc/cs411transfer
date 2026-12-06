CREATE TABLE IF NOT EXISTS UNIVERSITY_METRICS (
    UNITID INT PRIMARY KEY,
    state_code CHAR(2),
    in_state_tuition INT UNSIGNED,
    out_of_state_tuition INT UNSIGNED,
    earnings_10yr INT UNSIGNED,
    undergraduates INT UNSIGNED,
    admission_rate DECIMAL(7,6),
    CONSTRAINT fk_metrics_university FOREIGN KEY (UNITID) REFERENCES UNIVERSITY(UNITID),
    CONSTRAINT chk_metrics_admissions CHECK (admission_rate BETWEEN 0 AND 1)
) ENGINE=InnoDB;
