CREATE TABLE IF NOT EXISTS FAVORITE (
    UNITID INT PRIMARY KEY,
    note VARCHAR(500) NOT NULL DEFAULT '',
    priority TINYINT NOT NULL DEFAULT 3,
    CONSTRAINT fk_favorite_university
        FOREIGN KEY (UNITID) REFERENCES UNIVERSITY(UNITID),
    CONSTRAINT chk_favorite_priority

        CHECK (priority BETWEEN 1 AND 5)
) ENGINE=InnoDB;




CREATE TABLE IF NOT EXISTS FAVORITE_PRIORITY_HISTORY (
    change_id BIGINT AUTO_INCREMENT PRIMARY KEY,
    UNITID INT NOT NULL,
    old_priority TINYINT NOT NULL,
    new_priority TINYINT NOT NULL,
    changed_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,


    CONSTRAINT fk_history_favorite
        FOREIGN KEY (UNITID) REFERENCES FAVORITE(UNITID) ON DELETE CASCADE
) ENGINE=InnoDB;



DELIMITER $$

CREATE TRIGGER IF NOT EXISTS favorite_priority_changed
AFTER UPDATE ON FAVORITE
FOR EACH ROW
BEGIN
    IF OLD.priority <> NEW.priority THEN
        INSERT INTO FAVORITE_PRIORITY_HISTORY (UNITID, old_priority, new_priority)
        VALUES (NEW.UNITID, OLD.priority, NEW.priority);
    END IF;
END$$




CREATE PROCEDURE IF NOT EXISTS FavoriteMajorInsights(IN p_keyword VARCHAR(255))
READS SQL DATA
BEGIN
    DECLARE search_term VARCHAR(255);
    DECLARE search_pattern VARCHAR(512);

    SET search_term = TRIM(p_keyword);
    IF search_term IS NULL OR search_term = '' THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Enter a major keyword';
    END IF;
    SET search_term = TRIM(p_keyword);
    SET search_pattern = REPLACE(search_term, '!', '!!');
    SET search_pattern = REPLACE(search_pattern, '%', '!%');
    SET search_pattern = REPLACE(search_pattern, '_', '!_');
    SET search_pattern = CONCAT('%', search_pattern, '%');

    SELECT COUNT(DISTINCT favorite.UNITID) AS matching_school_count
    FROM FAVORITE AS favorite


    JOIN OFFERS AS offering ON offering.UNITID = favorite.UNITID
    JOIN PROGRAM AS program ON program.CIPCODE = offering.CIPCODE
    WHERE program.CIPDESC LIKE search_pattern ESCAPE '!';

    SELECT
        program.CIPCODE AS program_code,
        program.CIPDESC AS program_name,
        COUNT(DISTINCT favorite.UNITID) AS school_count
    FROM FAVORITE AS favorite
    JOIN OFFERS AS offering ON offering.UNITID = favorite.UNITID
    JOIN PROGRAM AS program ON program.CIPCODE = offering.CIPCODE

    WHERE program.CIPDESC LIKE search_pattern ESCAPE '!'
    GROUP BY program.CIPCODE, program.CIPDESC
    ORDER BY school_count DESC, program_name, program_code;
END$$

DELIMITER ;