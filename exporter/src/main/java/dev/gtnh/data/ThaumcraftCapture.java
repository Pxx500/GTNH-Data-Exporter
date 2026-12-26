package dev.gtnh.data;

import static dev.gtnh.data.Jsons.object;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import cpw.mods.fml.relauncher.ReflectionHelper;
import java.io.IOException;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import net.minecraft.item.ItemStack;
import thaumcraft.api.ThaumcraftApi;
import thaumcraft.api.aspects.Aspect;
import thaumcraft.api.aspects.AspectList;
import thaumcraft.api.crafting.CrucibleRecipe;
import thaumcraft.api.crafting.InfusionEnchantmentRecipe;
import thaumcraft.api.crafting.InfusionRecipe;
import thaumcraft.api.crafting.ShapedArcaneRecipe;
import thaumcraft.api.crafting.ShapelessArcaneRecipe;

final class ThaumcraftCapture {
    private final NativeCapture capture;

    ThaumcraftCapture(NativeCapture capture) { this.capture = capture; }

    void capture() throws IOException {
        List<?> recipes = ThaumcraftApi.getCraftingRecipes();
        JsonObject skipped = new JsonObject();
        Map<String, Integer> counts = new LinkedHashMap<>();
        for (int i = 0; i < recipes.size(); i++) {
            Object recipe = recipes.get(i);
            RecipeDeclaration entry = new RecipeDeclaration(capture, recipe);
            String kind;
            if (recipe instanceof CrucibleRecipe crucible) {
                kind = "crucible";
                entry.input("catalyst", crucible.catalyst);
                entry.output(crucible.getRecipeOutput());
                requirements(entry, crucible.key, crucible.aspects);
            } else if (recipe instanceof InfusionRecipe infusion) {
                kind = "infusion";
                // Even no-argument getters dispatch to stack-dependent overrides such as runic augmentation
                entry.input("central", declared(infusion, "recipeInput"));
                components(entry, declared(infusion, "components"));
                Object output = declared(infusion, "recipeOutput");
                if (output instanceof ItemStack) entry.output(output);
                else entry.conditions.add("native_output", capture.nativeValue(output));
                entry.conditions.addProperty("base_instability", (Integer) declared(infusion, "instability"));
                requirements(entry, declared(infusion, "research"), declared(infusion, "aspects"));
            } else if (recipe instanceof InfusionEnchantmentRecipe enchant) {
                kind = "infusion_enchantment";
                components(entry, enchant.components);
                entry.conditions.addProperty("base_instability", enchant.instability);
                entry.conditions.addProperty("base_xp", enchant.recipeXP);
                entry.conditions.addProperty("enchantment_id", enchant.enchantment.effectId);
                requirements(entry, enchant.research, enchant.aspects);
            } else if (recipe instanceof ShapedArcaneRecipe shaped) {
                kind = "arcane_shaped";
                entry.conditions.addProperty("width", shaped.width);
                entry.conditions.addProperty("height", shaped.height);
                if (shaped.input != null) for (Object slot : shaped.input) entry.input("grid", slot);
                entry.output(shaped.output);
                requirements(entry, shaped.research, shaped.aspects);
            } else if (recipe instanceof ShapelessArcaneRecipe shapeless) {
                kind = "arcane_shapeless";
                List<?> slots = ReflectionHelper.getPrivateValue(ShapelessArcaneRecipe.class, shapeless, "input");
                if (slots != null) for (Object slot : slots) entry.input("shapeless", slot);
                entry.output(ReflectionHelper.getPrivateValue(ShapelessArcaneRecipe.class, shapeless, "output"));
                requirements(entry, shapeless.research, shapeless.aspects);
            } else {
                String type = recipe.getClass().getName();
                skipped.addProperty(type, skipped.has(type) ? skipped.get(type).getAsInt() + 1 : 1);
                continue;
            }
            entry.emit("thaumcraft:" + kind, "Thaumcraft " + kind, "ThaumcraftApi.getCraftingRecipes", i);
            counts.merge(kind, 1, Integer::sum);
        }
        for (Map.Entry<String, Integer> family : counts.entrySet()) {
            capture.coverage("thaumcraft:" + family.getKey(), "partial", family.getValue(),
                "Native declarations. Dynamic aspects, research checks and NBT changes are unresolved");
        }
        capture.coverage("thaumcraft.crafting", "partial", recipes.size(), "ThaumcraftApi.getCraftingRecipes registry",
            object("declarations", counts, "other_classes", skipped));
    }

    private static <T> T declared(InfusionRecipe recipe, String field) {
        return ReflectionHelper.getPrivateValue(InfusionRecipe.class, recipe, field);
    }

    private static void components(RecipeDeclaration entry, ItemStack[] parts) throws IOException {
        if (parts != null) for (ItemStack part : parts) entry.input("component", part);
    }

    private static void requirements(RecipeDeclaration entry, String research, AspectList costs) {
        entry.conditions.addProperty("research", research);
        JsonArray amounts = new JsonArray();
        if (costs != null) for (Aspect aspect : costs.getAspects()) {
            if (aspect != null) amounts.add(object("tag", aspect.getTag(), "amount", costs.getAmount(aspect)));
        }
        entry.conditions.add("aspects", costs == null ? null : amounts);
    }
}
