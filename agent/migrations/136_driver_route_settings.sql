-- One station-wide setting. No driver locations, route history, or API credentials.
CREATE TABLE IF NOT EXISTS driver_route_settings (
    id TINYINT UNSIGNED PRIMARY KEY,
    station_lng DECIMAL(10,7) NULL,
    station_lat DECIMAL(10,7) NULL,
    segment_capacity TINYINT UNSIGNED NOT NULL DEFAULT 6,
    CONSTRAINT chk_route_singleton CHECK (id=1),
    CONSTRAINT chk_route_segment_capacity CHECK (segment_capacity BETWEEN 1 AND 50),
    CONSTRAINT chk_route_station CHECK (
        (station_lng IS NULL AND station_lat IS NULL) OR
        (station_lng IS NOT NULL AND station_lat IS NOT NULL AND
         station_lng>73 AND station_lng<136 AND station_lat>3 AND station_lat<54)
    )
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
INSERT IGNORE INTO driver_route_settings (id) VALUES (1);
