package dev.gtnh.data;

import static org.junit.Assert.*;

import com.google.gson.JsonNull;
import net.minecraft.nbt.NBTTagCompound;
import net.minecraft.nbt.NBTTagByte;
import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import net.minecraft.item.Item;
import net.minecraft.item.ItemStack;
import net.minecraftforge.oredict.OreDictionary;
import org.junit.Test;

public class NativeCaptureTest {
    @Test
    public void cropBreederKeepsNativeFlagsButCannotPromiseFixedSeedOrFluidQuantities() {
        JsonObject metadata = Jsons.object("mutation", Jsons.object("type",
            "com.gtnewhorizon.cropsnh.farming.mutation.CropMutation"));
        JsonObject conditions = Jsons.object("enabled", true, "fake", false, "native_metadata", metadata);
        assertEquals(Boolean.TRUE, NativeCapture.classifyGregTechRecipe("other", conditions, false));
        assertFalse(conditions.has("dynamic_inputs"));
        assertNull(NativeCapture.classifyGregTechRecipe("cropsnh.recipes.cropBreeder", conditions, false));
        assertEquals("unresolved", conditions.get("dynamic_inputs").getAsString());
        assertEquals("unresolved", conditions.get("dynamic_output").getAsString());
        assertFalse(conditions.get("fake").getAsBoolean());
        assertFalse(conditions.has("recipe_voltage_tier_status"));

        JsonObject unrelated = Jsons.object("enabled", true, "fake", false, "native_metadata", new JsonObject());
        assertEquals(Boolean.TRUE, NativeCapture.classifyGregTechRecipe("cropsnh.recipes.cropBreeder", unrelated, false));
        assertNull(NativeCapture.classifyGregTechRecipe("gt.recipe.eyeofharmony", unrelated, true));
        assertEquals("unresolved", unrelated.get("recipe_voltage_tier_status").getAsString());
    }

    @Test
    public void oreDictionaryInputKeepsGroupAndLiteralAlternativesWithIndependentPredicates() throws Exception {
        ItemStack base = new ItemStack(new Item(), 2, 0);
        ItemStack external = new ItemStack(new Item(), 7, 4);
        NBTTagCompound tag = new NBTTagCompound();
        tag.setByte("mode", (byte) 1);
        external.setTagCompound(tag);
        ItemStack wildcard = new ItemStack(new Item(), 1, OreDictionary.WILDCARD_VALUE);
        JsonObject result = NativeCapture.oreDictionarySlot(base, new ItemStack[] {external, wildcard, null},
            12, true, (stacks, id, nbt, unify) -> {
                assertFalse(unify);
                ItemStack stack = stacks[0];
                String mode = id >= 0 ? "ore_dict" : stack.getItemDamage() == OreDictionary.WILDCARD_VALUE
                    ? "wildcard" : "exact";
                return Jsons.object("role", "consume", "choices", Jsons.array(Jsons.object(
                    "amount", stack.stackSize, "metadata", stack.getItemDamage(), "nbt", TypedNbt.encode(stack.getTagCompound()),
                    "match", Jsons.object("mode", mode, "nbt_sensitive", nbt, "group_id", id >= 0 ? "ore:example" : null))));
            });
        JsonArray choices = result.getAsJsonArray("choices");
        assertEquals(3, choices.size());
        JsonObject group = choices.get(0).getAsJsonObject();
        JsonObject literal = choices.get(1).getAsJsonObject();
        JsonObject anyMetadata = choices.get(2).getAsJsonObject();
        assertEquals("ore_dict", group.getAsJsonObject("match").get("mode").getAsString());
        assertFalse(group.getAsJsonObject("match").get("nbt_sensitive").getAsBoolean());
        assertEquals("exact", literal.getAsJsonObject("match").get("mode").getAsString());
        assertTrue(literal.getAsJsonObject("match").get("nbt_sensitive").getAsBoolean());
        assertEquals(4, literal.get("metadata").getAsInt());
        assertEquals(7, literal.get("native_amount").getAsInt());
        assertEquals(TypedNbt.encode(tag), literal.get("nbt"));
        assertEquals("wildcard", anyMetadata.getAsJsonObject("match").get("mode").getAsString());
        for (com.google.gson.JsonElement choice : choices) assertEquals(2, choice.getAsJsonObject().get("amount").getAsInt());
        assertEquals(7, external.stackSize);
    }
    @Test
    public void nativeValuesPreserveStandaloneTagsInInfusionOutputArrays() throws Exception {
        NativeCapture capture = new NativeCapture(null, "test");
        NBTTagByte byteTag = new NBTTagByte((byte) 1);
        NBTTagCompound compound = new NBTTagCompound();
        compound.setByte("goggles", (byte) 1);
        JsonArray values = capture.nativeValue(new Object[] {"goggles", byteTag, compound}).getAsJsonArray();
        assertEquals("goggles", values.get(0).getAsString());
        assertEquals(TypedNbt.encode(byteTag), values.get(1));
        assertEquals(TypedNbt.encode(compound), values.get(2));
        assertEquals("byte", values.get(1).getAsJsonObject().get("type").getAsString());
    }
    @Test
    public void exactResourceIdentitySeparatesNativeTagTypesMetadataAndKind() {
        NBTTagCompound byteTag = new NBTTagCompound();
        byteTag.setByte("mode", (byte) 1);
        NBTTagCompound intTag = new NBTTagCompound();
        intTag.setInteger("mode", 1);
        String identity = NativeCapture.resourceKey("item", "catalog:component", 55, TypedNbt.encode(byteTag));
        assertNotEquals(identity, NativeCapture.resourceKey("item", "catalog:component", 55, TypedNbt.encode(intTag)));
        assertNotEquals(identity, NativeCapture.resourceKey("item", "catalog:component", 56, TypedNbt.encode(byteTag)));
        assertNotEquals(identity, NativeCapture.resourceKey("fluid", "catalog:component", 55, TypedNbt.encode(byteTag)));
        assertNotEquals(identity, NativeCapture.resourceKey("item", "other:component", 55, TypedNbt.encode(byteTag)));
        assertNotEquals(NativeCapture.resourceKey("item", "catalog:component", 55, JsonNull.INSTANCE),
            NativeCapture.resourceKey("item", "catalog:component", 55, TypedNbt.encode(new NBTTagCompound())));
    }

    @Test
    public void catalogAndResourceIdentityUseCanonicalNativeCompoundOrdering() {
        NBTTagCompound catalog = new NBTTagCompound();
        catalog.setInteger("voltage", 4);
        catalog.setString("owner", "native");
        NBTTagCompound resource = new NBTTagCompound();
        resource.setString("owner", "native");
        resource.setInteger("voltage", 4);
        assertEquals(NativeCapture.resourceKey("item", "catalog:component", 55, TypedNbt.encode(catalog)),
            NativeCapture.resourceKey("item", "catalog:component", 55, TypedNbt.encode(resource)));
    }
}
