package dev.gtnh.data;

import static dev.gtnh.data.Jsons.object;

import codechicken.nei.PositionedStack;
import codechicken.nei.recipe.FuelRecipeHandler;
import codechicken.nei.recipe.GuiCraftingRecipe;
import codechicken.nei.recipe.ICraftingHandler;
import codechicken.nei.recipe.TemplateRecipeHandler;
import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import forestry.factory.recipes.nei.NEIHandlerBottler;
import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import net.minecraftforge.fluids.FluidTank;

/** Reads reviewed crafting views once per crafting registration on the client thread. */
final class NeiCatalogCapture {
    private final NativeCapture capture;
    private JsonObject shuttleSource;

    NeiCatalogCapture(NativeCapture capture) { this.capture = capture; }

    static Set<String> catalogs() throws IOException {
        Set<String> names = new HashSet<>();
        try (BufferedReader reader = new BufferedReader(new InputStreamReader(
            NeiCatalogCapture.class.getResourceAsStream("/nei-catalogs.txt"), StandardCharsets.UTF_8))) {
            String line;
            while ((line = reader.readLine()) != null) {
                if (line.startsWith("#")) continue;
                String[] fields = line.split(";", -1);
                if (fields.length != 4) throw new IOException("Malformed NEI catalog entry: " + line);
                if ("views".equals(fields[2])) names.add(fields[0]);
            }
        }
        return names;
    }

    void capture() throws IOException {
        if (cpw.mods.fml.common.Loader.isModLoaded("GalacticraftAmunRa")) {
            try {
                shuttleSource = CatalogSources.shuttle(capture);
            } catch (ReflectiveOperationException | RuntimeException | LinkageError error) {
                shuttleSource = object("status", "error", "type", error.getClass().getName(), "reason", error.getMessage());
                capture.coverage("amunra:shuttle", "error", 0, "Native shuttle source could not be read", shuttleSource);
            }
        }
        Set<String> selected = catalogs();
        List<ICraftingHandler> handlers = new ArrayList<>(GuiCraftingRecipe.craftinghandlers);
        handlers.addAll(GuiCraftingRecipe.serialCraftingHandlers);
        Map<String, List<ICraftingHandler>> byClass = new LinkedHashMap<>();
        for (ICraftingHandler handler : handlers) {
            String name = handler.getClass().getName();
            if (selected.contains(name)) byClass.computeIfAbsent(name, key -> new ArrayList<>()).add(handler);
        }
        for (Map.Entry<String, List<ICraftingHandler>> group : byClass.entrySet()) catalog(group.getValue(), group.getKey());
        if (cpw.mods.fml.common.Loader.isModLoaded("appliedenergistics2")) new FacadeCapture(capture).capture();
        if (cpw.mods.fml.common.Loader.isModLoaded("gendustry")) new GendustryCapture(capture).capture();
    }

    private void catalog(List<ICraftingHandler> registrations, String name) throws IOException {
        String family = "nei:" + name;
        int emitted = 0;
        int count = 0;
        JsonArray failures = new JsonArray();
        for (ICraftingHandler original : registrations) try {
            ICraftingHandler handler = NeiReferenceCapture.allRecipes(original);
            int size = handler.numRecipes();
            if (size < 0) throw new IllegalStateException("Negative recipe count");
            count += size;
            String label = handler.getRecipeName();
            for (int i = 0; i < size; i++) {
                try {
                    RecipeDeclaration entry = new RecipeDeclaration(capture, handler);
                    entry.conditions.addProperty("scope", "nei_display_only");
                    if (handler instanceof FuelRecipeHandler fuel) {
                        FuelRecipeHandler.CachedFuelRecipe recipe = (FuelRecipeHandler.CachedFuelRecipe) fuel.arecipes.get(i);
                        slot(entry, recipe.fuel.stack, "fuel");
                        entry.conditions.addProperty("burn_ticks", recipe.fuel.burnTime);
                    } else {
                        for (PositionedStack stack : handler.getIngredientStacks(i)) slot(entry, stack, "display_ingredient");
                        PositionedStack result = handler.getResultStack(i);
                        if (result != null) {
                            entry.conditions.add("display_result", display(result));
                            if (result.items.length == 1) entry.output(result.items[0]);
                        }
                        JsonArray auxiliary = new JsonArray();
                        for (PositionedStack stack : handler.getOtherStacks(i)) {
                            if (stack != null) auxiliary.add(display(stack));
                        }
                        if (auxiliary.size() > 0) entry.conditions.add("display_other_stacks", auxiliary);
                        if (handler instanceof NEIHandlerBottler bottler) {
                            NEIHandlerBottler.CachedBottlerRecipe recipe =
                                (NEIHandlerBottler.CachedBottlerRecipe) bottler.arecipes.get(i);
                            JsonArray choices = new JsonArray();
                            for (FluidTank tank : recipe.getFluidTank().tanks) choices.add(capture.nativeValue(tank.getFluid()));
                            entry.input("fluid_tank", null).add("choices", choices);
                        }
                        if (name.equals("net.bdew.gendustry.nei.ExtractorHandler")) {
                            Object recipe = ((TemplateRecipeHandler) handler).arecipes.get(i);
                            entry.conditions.add("extractor_out", capture.nativeValue(recipe.getClass().getMethod("out").invoke(recipe)));
                        }
                    }
                    entry.conditions.addProperty("handler_id", original.getHandlerId());
                    entry.emit(family, label, name, count - size + i);
                    emitted++;
                } catch (RuntimeException | LinkageError | ReflectiveOperationException error) {
                    failures.add(object("index", i, "type", error.getClass().getName(), "reason", error.getMessage()));
                }
            }
        } catch (RuntimeException | LinkageError error) {
            failures.add(object("type", error.getClass().getName(), "reason", error.getMessage()));
        }
        JsonObject details = object("handler", name, "registrations", registrations.size(),
            "display_count", count, "failures", failures);
        try {
            JsonObject source = CatalogSources.inspect(name, shuttleSource);
            if (source != null) {
                details.add("native_source", source);
                if (source.has("status") && "error".equals(source.get("status").getAsString())) {
                    failures.add(object("stage", "native_source", "type", source.get("type"), "reason", source.get("reason")));
                }
            }
        } catch (ReflectiveOperationException | RuntimeException | LinkageError error) {
            failures.add(object("stage", "native_source", "type", error.getClass().getName(), "reason", error.getMessage()));
        }
        capture.coverage(family, failures.size() == 0 ? "partial" : "error", emitted,
            "NEI all-recipes display. Custom rendering, predicates, yield and execution are not inferred", details);
    }

    private void slot(RecipeDeclaration entry, PositionedStack stack, String origin) throws IOException {
        if (stack == null) {
            entry.input(origin, null);
            return;
        }
        JsonObject slot = entry.input(origin, stack.items);
        slot.addProperty("x", stack.relx);
        slot.addProperty("y", stack.rely);
        slot.addProperty("display_chance", stack.getChance());
    }

    private JsonObject display(PositionedStack stack) throws IOException {
        return object("x", stack.relx, "y", stack.rely, "display_chance", stack.getChance(),
            "alternatives", capture.nativeValue(stack.items));
    }
}
