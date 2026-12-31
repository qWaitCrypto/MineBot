package dev.minebot.client.body;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

class BlockBatchTest {
    private static JsonObject single(int x, int y, int z) {
        JsonObject cell = new JsonObject();
        cell.addProperty("x", x);
        cell.addProperty("y", y);
        cell.addProperty("z", z);
        cell.addProperty("type", x == 0 ? "minecraft:water" : "minecraft:air");
        if (x == 0) cell.addProperty("fluid_source", y == 1);
        return cell;
    }

    private static JsonObject read(String query) {
        return BlockBatch.read(JsonParser.parseString(query).getAsJsonObject(), BlockBatchTest::single);
    }

    @Test void reversedBoxAndExplicitListMatchSingleReadsInOrder() {
        JsonArray expected = new JsonArray();
        for (int y = 0; y <= 1; y++) for (int z = -1; z <= 1; z++) for (int x = -1; x <= 1; x++)
            expected.add(single(x, y, z));
        assertEquals(expected, read("{start:[1,1,-1],end:[-1,0,1]}").get("blocks"));
        JsonArray list = read("{cells:[[1,1,1],[-1,0,0],[1,1,1]]}").getAsJsonArray("blocks");
        assertEquals(single(1,1,1), list.get(0));
        assertEquals(single(-1,0,0), list.get(1));
        assertEquals(list.get(0), list.get(2));
    }

    @Test void aPalettePreservesTheLastLayerAndThePropertiesOfEachState() {
        JsonObject data = read("{palette:true,start:[255,1,7],end:[-256,0,0]}");
        assertTrue(data.get("complete").getAsBoolean());
        var states = data.getAsJsonArray("palette");
        assertEquals(3, states.size());
        var cells = data.getAsJsonArray("blocks");
        assertEquals(8192, cells.size());
        int i = 0;
        for (int y=0; y<2; y++) for (int z=0; z<8; z++) for (int x=-256; x<256; x++) {
            var p = cells.get(i++).getAsJsonArray();
            var fact = states.get(p.get(3).getAsInt()).getAsJsonObject().deepCopy();
            fact.add("x", p.get(0));
            fact.add("y", p.get(1));
            fact.add("z", p.get(2));
            assertEquals(single(x,y,z), fact);
        }
        assertTrue(data.toString().length() < 1024 * 1024);
        assertTrue(read("{palette:true,start:[0,0,0],end:[8192,0,0]}").get("truncated").getAsBoolean());
        assertFalse(read("{palette:true,start:[0,0,0],end:[1000,0,0],condition:{type:'air'}}").has("palette"));
    }

    @Test void filtersBeforeCappingAndReportsUnknownCoverage() {
        JsonObject data = read("{start:[-600,0,0],end:[1,1,0],condition:{type:'water',fluid_source:true}}");
        assertEquals(1, data.getAsJsonArray("blocks").size());
        assertEquals(single(0,1,0), data.getAsJsonArray("blocks").get(0));
        assertFalse(data.get("truncated").getAsBoolean());
        JsonObject unknown = BlockBatch.read(JsonParser.parseString("{cells:[[0,0,0]],condition:{type:'air'}}").getAsJsonObject(),
            (x,y,z) -> JsonParser.parseString("{observed:false,state:'UNKNOWN'}").getAsJsonObject());
        assertEquals(1, unknown.get("unread").getAsInt());
        assertEquals(0, unknown.getAsJsonArray("blocks").size());
    }

    @Test void outputAndTraversalAreBothBounded() {
        JsonObject data = read("{start:[0,0,0],end:[512,0,0]}");
        assertTrue(data.get("truncated").getAsBoolean());
        assertEquals(512, data.getAsJsonArray("blocks").size());
        assertFalse(read("{start:[0,0,0],end:[511,0,0]}").get("truncated").getAsBoolean());
        assertTrue(read("{start:[-2147483648,0,0],end:[2147483647,0,0],condition:{type:'sand'}}")
            .get("truncated").getAsBoolean());
    }

    @Test void denseScanKeepsTestingEvenAfterDetailsFillUp() {
        JsonObject data = read("{start:[1,1,0],end:[-599,0,0],condition:{type:'air'}}");
        assertEquals(512, data.getAsJsonArray("blocks").size());
        assertEquals(1202, data.get("visited").getAsInt());
        assertEquals(("#".repeat(599) + ".#").repeat(2), data.get("match_mask").getAsString());
        assertTrue(data.get("truncated").getAsBoolean());
        assertFalse(data.get("complete").getAsBoolean());
        assertFalse(read("{start:[1,0,0],end:[-599,0,0]}").has("match_mask"));
    }

    @Test void unknownScanCellsAndTheVisitCapAreDistinctFromMisses() {
        JsonObject data = BlockBatch.read(JsonParser.parseString(
            "{start:[-1,0,0],end:[10000,0,0],condition:{type:'water'}}").getAsJsonObject(),
            (x,y,z) -> x == 1 ? JsonParser.parseString("{observed:false}").getAsJsonObject() : single(x,y,z));
        assertEquals(8192, data.get("visited").getAsInt());
        assertEquals(".#?" + ".".repeat(8189), data.get("match_mask").getAsString());
        assertEquals(1, data.get("unread").getAsInt());
        assertTrue(data.get("truncated").getAsBoolean());
    }
}
