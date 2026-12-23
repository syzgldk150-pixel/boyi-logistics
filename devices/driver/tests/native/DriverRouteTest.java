package cn.boyi.driver;

import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.util.HashMap;
import java.util.Locale;
import java.util.Map;

import cn.boyi.driver.DriverRoute.Fix;
import cn.boyi.driver.DriverRoute.Point;

/** Standalone JVM tests. Uses synthetic positions, no emulator, map app or network. */
public final class DriverRouteTest {
    private static void check(boolean condition) {
        if (!condition) throw new AssertionError();
    }

    private static void reject(Runnable action) {
        try { action.run(); }
        catch (IllegalArgumentException expected) { return; }
        throw new AssertionError("Expected invalid route to be rejected");
    }

    private static Map<String, String> query(String uri) {
        Map<String, String> params = new HashMap<>();
        for (String pair : uri.substring(uri.indexOf('?') + 1).split("&")) {
            String[] parts = pair.split("=", 2);
            check(params.put(parts[0], URLDecoder.decode(parts[1], StandardCharsets.UTF_8)) == null);
        }
        check(params.get("sourceApplication").equals("cn.boyi.driver"));
        check(params.get("dev").equals("0"));
        check(!params.containsKey("slon") && !params.containsKey("slat"));
        return params;
    }

    private static void navigation() {
        Point first = new Point(111.4, 27.1, 17, false);
        Point second = new Point(111.41, 27.2, 18, false);
        Point depot = new Point(111.42, 27.3, null, true);
        String one = DriverRoute.uri(new Point[]{first});
        check(one.startsWith("androidamap://navi?"));
        Map<String, String> single = query(one);
        check(single.get("poiname").equals("第17站"));
        check(single.get("lon").equals("111.400000") && single.get("lat").equals("27.100000"));
        check(!single.containsKey("vian"));
        check(query(DriverRoute.uri(new Point[]{depot})).get("poiname").equals("邵阳大祥S站"));

        String many = DriverRoute.uri(new Point[]{first, second, depot});
        check(many.startsWith("amapuri://route/plan/?"));
        Map<String, String> params = query(many);
        check(params.get("t").equals("0") && params.get("vian").equals("2"));
        check(params.get("vialons").equals("111.400000|111.410000"));
        check(params.get("vialats").equals("27.100000|27.200000"));
        check(params.get("vianames").equals("第17站|第18站"));
        check(params.get("dlon").equals("111.420000") && params.get("dlat").equals("27.300000"));
        check(params.get("dname").equals("邵阳大祥S站"));
        Map<String, String> reversed = query(DriverRoute.uri(new Point[]{second, first}));
        check(reversed.get("vian").equals("1") && reversed.get("vianames").equals("第18站"));
        check(reversed.get("dname").equals("第17站"));

        Point[] segment = new Point[50];
        for (int i = 0; i < segment.length; i++)
            segment[i] = new Point(111 + i * .01, 27.1, i + 51, false);
        Map<String, String> large = query(DriverRoute.uri(segment));
        check(large.get("vian").equals("49"));
        check(large.get("vianames").split("[|]").length == 49);
        check(large.get("vianames").startsWith("第51站|") && large.get("vianames").endsWith("|第99站"));
        check(large.get("dname").equals("第100站"));
        reject(() -> DriverRoute.uri(new Point[51]));
        reject(() -> DriverRoute.uri(new Point[0]));
        reject(() -> DriverRoute.uri(new Point[]{depot, first}));
        reject(() -> DriverRoute.uri(new Point[]{first, second, first}));
        reject(() -> new Point(Double.NaN, 27, 1, false));
        reject(() -> new Point(111, Double.POSITIVE_INFINITY, 1, false));
        reject(() -> new Point(27, 111, 1, false));
        reject(() -> new Point("111&other=1", 27, 1, false));
        reject(() -> new Point(111, 27, 0, false));
        reject(() -> new Point(111, 27, 2.5, false));
        reject(() -> new Point(111, 27, "客户姓名", false));
        reject(() -> new Point(111, 27, 1, true));
    }

    private static void placeLookup() {
        String pin = DriverRoute.placeUri("111.4,27.21", null);
        check(pin.startsWith("androidamap://viewMap?"));
        Map<String, String> point = query(pin);
        check(point.size() == 5 && point.get("poiname").equals("送货点"));
        check(point.get("lon").equals("111.400000") && point.get("lat").equals("27.210000"));
        String address = "示例路 A+B & 支路 #12 号";
        String lookup = DriverRoute.placeUri(null, address);
        check(lookup.startsWith("androidamap://poi?") && lookup.contains("%20"));
        Map<String, String> words = query(lookup);
        check(words.size() == 3 && words.get("keywords").equals(address));
        reject(() -> DriverRoute.placeUri(null, "  "));
        reject(() -> DriverRoute.placeUri(null, null));
        reject(() -> DriverRoute.placeUri("111,27", address));
        reject(() -> DriverRoute.placeUri("111,27,0", null));
        reject(() -> DriverRoute.placeUri("27,111", null));
        reject(() -> DriverRoute.placeUri("111,NaN", null));
        reject(() -> DriverRoute.placeUri("111,27&x=5", null));
    }

    private static void fixQuality() {
        check(DriverRoute.checkFix(111, 27, 5, 0) == Fix.OK);
        check(DriverRoute.checkFix(111, 27, 100, 20_000) == Fix.OK);
        check(DriverRoute.checkFix(111, 27, 5, 20_001) == Fix.STALE);
        check(DriverRoute.checkFix(111, 27, 5, -1) == Fix.STALE);
        check(DriverRoute.checkFix(111, 27, 101, 1) == Fix.INACCURATE);
        check(DriverRoute.checkFix(111, 27, 0, 1) == Fix.INACCURATE);
        check(DriverRoute.checkFix(111, 27, Float.NaN, 1) == Fix.INACCURATE);
        check(DriverRoute.checkFix(Double.NaN, 27, 1, 1) == Fix.INVALID);
        check(DriverRoute.checkFix(0, 0, 1, 1) == Fix.INVALID);
    }

    public static void main(String[] args) {
        Locale.setDefault(Locale.FRANCE);  // A comma decimal separator must not change coordinates.
        navigation();
        placeLookup();
        fixQuality();
        System.out.println("DriverRouteTest passed");
    }
}
