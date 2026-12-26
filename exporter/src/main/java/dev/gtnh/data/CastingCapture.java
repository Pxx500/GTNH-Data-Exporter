package dev.gtnh.data;

import java.io.IOException;
import tconstruct.library.TConstructRegistry;
import tconstruct.library.crafting.CastingRecipe;
import tconstruct.library.crafting.LiquidCasting;

final class CastingCapture {
    private final NativeCapture capture;

    CastingCapture(NativeCapture capture) { this.capture = capture; }

    void capture() throws IOException {
        casting(TConstructRegistry.getTableCasting(), "tconstruct:casting_table", "Casting Table");
        casting(TConstructRegistry.getBasinCasting(), "tconstruct:casting_basin", "Casting Basin");
    }

    private void casting(LiquidCasting registry, String family, String label) throws IOException {
        int count = 0;
        for (CastingRecipe recipe : registry.getCastingRecipes()) {
            RecipeDeclaration entry = new RecipeDeclaration(capture, recipe);
            entry.input("casting_metal", recipe.castingMetal);
            entry.input("cast", recipe.cast);
            entry.conditions.addProperty("consume_cast", recipe.consumeCast);
            entry.conditions.addProperty("ignore_nbt", recipe.ignoreNBT);
            entry.conditions.addProperty("cool_time", recipe.coolTime);
            entry.output(recipe.output);
            entry.emit(family, label, "LiquidCasting.getCastingRecipes", count++);
        }
        capture.coverage(family, "partial", count, "Native casting declarations. Custom matches and result transformations are unresolved");
    }
}
