package cn.boyi.driver;

import java.io.UnsupportedEncodingException;
import java.net.URLEncoder;
import java.util.HashSet;
import java.util.Locale;
import java.util.Set;
import java.util.StringJoiner;

/** Navigation uses generated labels. Place lookup sends either a point or an address. */
final class DriverRoute {
    static final int MAX_POINTS = 50; // Bridge payload guard, not an advertised limit of any AMap version.
    static final String PACKAGE = "com.autonavi.minimap";
    private static final String SOURCE = "sourceApplication=cn.boyi.driver&dev=0";
    static final long TIMEOUT_MS = 20_000;
    static final float MAX_ACCURACY_M = 100;

    enum Fix { OK, STALE, INACCURATE, INVALID }

    static Fix checkFix(double lng, double lat, float accuracy, long ageMs) {
        if (!(lng > 73 && lng < 136 && lat > 3 && lat < 54)) return Fix.INVALID;
        if (ageMs < 0 || ageMs > TIMEOUT_MS) return Fix.STALE;
        if (!(accuracy > 0 && accuracy <= MAX_ACCURACY_M)) return Fix.INACCURATE;
        return Fix.OK;
    }

    static final class Point {
        final String lng, lat, name;
        final int number;

        Point(Object longitude, Object latitude, Object stopNumber, boolean depot) {
            if (!(longitude instanceof Number) || !(latitude instanceof Number))
                throw new IllegalArgumentException();
            lng = coordinate((Number) longitude, 73, 136);
            lat = coordinate((Number) latitude, 3, 54);
            if (depot) {
                if (stopNumber != null) throw new IllegalArgumentException();
                number = 0;
                name = encode("邵阳大祥S站");
            } else {
                if (!(stopNumber instanceof Number)) throw new IllegalArgumentException();
                Number n = (Number) stopNumber;
                number = n.intValue();
                if (number <= 0 || number > 99_999 || n.doubleValue() != number)
                    throw new IllegalArgumentException();
                name = encode("第" + number + "站");
            }
        }

        private static String coordinate(Number value, int low, int high) {
            double d = value.doubleValue();
            if (!(d > low && d < high)) throw new IllegalArgumentException();
            return String.format(Locale.ROOT, "%.6f", d);
        }
    }

    private static String encode(String label) {
        try {
            return URLEncoder.encode(label, "UTF-8");
        } catch (UnsupportedEncodingException impossible) {
            throw new AssertionError(impossible);
        }
    }

    static String placeUri(String position, String keyword) {
        if (position == null) {
            if (keyword == null || keyword.trim().isEmpty()) throw new IllegalArgumentException();
            return "androidamap://poi?" + SOURCE + "&keywords=" + encode(keyword.trim()).replace("+", "%20");
        }
        String[] pair = position.split(",", -1);
        if (pair.length != 2 || keyword != null) throw new IllegalArgumentException();
        String lon = Point.coordinate(Double.parseDouble(pair[0]), 73, 136);
        String lat = Point.coordinate(Double.parseDouble(pair[1]), 3, 54);
        return "androidamap://viewMap?" + SOURCE + "&poiname=" + encode("送货点")
                + "&lon=" + lon + "&lat=" + lat;
    }

    static String uri(Point[] stops) {
        if (stops.length < 1 || stops.length > MAX_POINTS) throw new IllegalArgumentException();
        Point destination = stops[stops.length - 1];
        if (stops.length == 1) {
            return "androidamap://navi?" + SOURCE + "&style=0&lat=" + destination.lat
                    + "&lon=" + destination.lng + "&poiname=" + destination.name;
        }
        // Omit origin: AMap starts at the driver's current position at each handoff.
        StringJoiner lons = new StringJoiner("|");
        StringJoiner lats = new StringJoiner("|");
        StringJoiner labels = new StringJoiner("|");
        Set<Integer> numbers = new HashSet<>();
        numbers.add(destination.number);
        for (int i = 0; i < stops.length - 1; i++) {
            Point p = stops[i];
            if (p.number == 0 || !numbers.add(p.number)) throw new IllegalArgumentException();
            lons.add(p.lng);
            lats.add(p.lat);
            labels.add(p.name);
        }
        return "amapuri://route/plan/?" + SOURCE + "&t=0&m=0&dlat=" + destination.lat
                + "&dlon=" + destination.lng + "&dname=" + destination.name
                + "&vian=" + (stops.length - 1) + "&vialons=" + lons
                + "&vialats=" + lats + "&vianames=" + labels;
    }

    private DriverRoute() {}
}
