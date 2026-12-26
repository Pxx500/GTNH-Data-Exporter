package dev.gtnh.data;

import static dev.gtnh.data.Jsons.object;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import java.io.IOException;
import net.minecraft.block.Block;
import net.minecraftforge.oredict.OreDictionary;

/** Records literal ingredients without inferring consumption, matching predicates or yield. */
final class RecipeDeclaration {
    private final NativeCapture capture;
    private final JsonArray inputs = new JsonArray();
    private final JsonArray outputs = new JsonArray();
    final JsonObject conditions;

    RecipeDeclaration(NativeCapture capture, Object recipe) {
        this.capture = capture;
        conditions = object("native_class", recipe.getClass().getName(), "native_inputs", inputs,
            "dynamic_inputs", "unresolved", "dynamic_output", "unresolved");
    }

    JsonObject input(String origin, Object ingredient) throws IOException {
        JsonArray choices = new JsonArray();
        JsonObject slot = object("native_slot", inputs.size(), "native_origin", origin, "choices", choices);
        inputs.add(slot);
        if (ingredient instanceof String ore) {
            slot.addProperty("ore_dictionary", ore);
            ingredient = OreDictionary.getOres(ore, false);
        } else if (ingredient instanceof Block block) {
            slot.addProperty("block", Block.blockRegistry.getNameForObject(block));
            return slot;
        }
        JsonElement value = capture.nativeValue(ingredient);
        if (value.isJsonArray()) {
            for (JsonElement entry : value.getAsJsonArray()) choices.add(entry);
        } else if (!value.isJsonNull()) choices.add(value);
        return slot;
    }

    void output(Object product) throws IOException {
        if (product == null) return;
        addProduct(outputs, conditions, capture.nativeValue(product).getAsJsonObject());
    }

    static void addProduct(JsonArray outputs, JsonObject conditions, JsonObject stack) {
        if (stack.get("resource_id").isJsonNull() || stack.get("amount").getAsInt() <= 0) {
            if (!conditions.has("unresolved_products")) conditions.add("unresolved_products", new JsonArray());
            conditions.getAsJsonArray("unresolved_products").add(stack);
            return;
        }
        stack.add("chance", null);
        outputs.add(stack);
    }

    void emit(String family, String label, String owner, int index) throws IOException {
        capture.emitProcess(family, label, new JsonArray(), outputs, null, null, null, null,
            conditions, object("owner", owner, "index", index));
    }
}
