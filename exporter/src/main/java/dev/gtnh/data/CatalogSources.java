package dev.gtnh.data;

import static dev.gtnh.data.Jsons.object;

import appeng.core.AEConfig;
import appeng.core.features.AEFeature;
import com.google.gson.JsonObject;
import cpw.mods.fml.relauncher.ReflectionHelper;
import forestry.api.genetics.AlleleManager;
import forestry.api.genetics.ISpeciesRoot;
import ic2.api.item.ILatheItem;
import ic2.api.recipe.IMachineRecipeManager;
import ic2.api.recipe.Recipes;
import java.io.IOException;
import java.util.Collection;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import net.minecraft.item.Item;
import net.minecraft.item.ItemStack;
import net.minecraft.item.crafting.CraftingManager;
import net.minecraft.item.crafting.ShapelessRecipes;
import net.minecraftforge.common.FishingHooks;
import net.minecraftforge.oredict.ShapelessOreRecipe;

/** Native observations independent of NEI display counts. Only read the source of a registered handler. */
final class CatalogSources {
    private static final String IC2 = "ic2.neiIntegration.core.recipehandler.";
    private static final String RAIL = "tonius.neiintegration.mods.railcraft.";
    private static final String ETF = "ganymedes01.etfuturum.compat.nei.";
    private static final String AMUN = "de.katzenpapst.amunra.nei.recipehandler.";
    private static final String RAIL_MANAGER = "mods.railcraft.api.crafting.RailcraftCraftingManager";
    private static final String HELPER = "de.katzenpapst.amunra.crafting.RecipeHelper";

    private CatalogSources() {}

    static JsonObject inspect(String name, JsonObject shuttleSource) throws ReflectiveOperationException {
        switch (name) {
            case IC2 + "BlastFurnaceRecipeHandler": return machine("blastfurance", Recipes.blastfurance);
            case IC2 + "BlockCutterRecipeHandler": return machine("blockcutter", Recipes.blockcutter);
            case IC2 + "CentrifugeRecipeHandler": return machine("centrifuge", Recipes.centrifuge);
            case IC2 + "CompressorRecipeHandler": return machine("compressor", Recipes.compressor);
            case IC2 + "ExtractorRecipeHandler": return machine("extractor", Recipes.extractor);
            case IC2 + "MaceratorRecipeHandler": return machine("macerator", Recipes.macerator);
            case IC2 + "MetalFormerRecipeHandlerExtruding": return machine("metalformerExtruding", Recipes.metalformerExtruding);
            case IC2 + "MetalFormerRecipeHandlerRolling": return machine("metalformerRolling", Recipes.metalformerRolling);
            case IC2 + "OreWashingRecipeHandler": return machine("oreWashing", Recipes.oreWashing);
            case IC2 + "LatheRecipeHandler":
                int types = 0;
                for (Object item : Item.itemRegistry) if (item instanceof ILatheItem) types++;
                return object("source", "Item.itemRegistry", "lathe_item_types", types, "scope", "stack_dependent");
            case "advsolar.client.nei.MTRecipeHandler":
                return recipes("MTRecipeManager.transformerRecipes", field("advsolar.utils.MTRecipeManager", "transformerRecipes"));
            case RAIL + "RecipeHandlerRockCrusher":
                return recipes("RailcraftCraftingManager.rockCrusher", call(field(RAIL_MANAGER, "rockCrusher"), "getRecipes"));
            case RAIL + "RecipeHandlerRollingMachineShapeless":
                Collection<?> rolling = (Collection<?>) call(field(RAIL_MANAGER, "rollingMachine"), "getRecipeList");
                int shapeless = 0;
                for (Object recipe : rolling) {
                    if (recipe instanceof ShapelessRecipes || recipe instanceof ShapelessOreRecipe) shapeless++;
                }
                return object("source", "RailcraftCraftingManager.rollingMachine", "registry_count", rolling.size(),
                    "shapeless_count", shapeless);
            case ETF + "BlastFurnaceRecipeHandler": return smelting("BlastFurnaceRecipes");
            case ETF + "SmokerRecipeHandler": return smelting("SmokerRecipes");
            case "com.bymarcin.openglasses.integration.nei.recipe.RecipeHandlerOpenGlassesChatBoxUpgrade":
                return crafting("com.bymarcin.openglasses.recipe.RecipeOpenGlassesChatBoxUpgrade");
            case "net.bdew.gendustry.nei.TemplateCraftingHandler":
                return crafting("net.bdew.gendustry.forestry.GeneRecipe");
            case "gcewing.projectblue.nei.NEIRecipeHandler":
                return recipes("ControlPanelRecipes.recipes", field("gcewing.projectblue.ControlPanelRecipes", "recipes"));
            case "com.rwtema.extrautils.nei.SoulHandler":
                JsonObject soul = crafting("com.rwtema.extrautils.crafting.RecipeSoul");
                soul.addProperty("soul_enabled", (Boolean) field("com.rwtema.extrautils.ExtraUtils", "soulEnabled"));
                soul.addProperty("sword_enabled", (Boolean) field("com.rwtema.extrautils.ExtraUtils", "ethericSwordEnabled"));
                return soul;
            case AMUN + "ARCircuitFab":
                return recipes(HELPER + ".getCircuitFabricatorRecipes", invoke(HELPER, "getCircuitFabricatorRecipes"));
            case AMUN + "ARNasaWorkbenchShuttle":
                return shuttleSource;
            case "logisticspipes.nei.NEISolderingStationRecipeManager":
                return recipes("SolderingStationRecipes.getRecipes",
                    invoke("logisticspipes.recipes.SolderingStationRecipes", "getRecipes"));
            case "galaxyspace.core.nei.AssemblyMachineRecipeHandler":
                return recipes("AssemblyRecipes.getRecipeList", invoke("galaxyspace.core.recipe.AssemblyRecipes", "getRecipeList"));
            case "net.bdew.neiaddons.forestry.butterflies.ButterflyBreedingHandler":
                ISpeciesRoot root = AlleleManager.alleleRegistry.getSpeciesRoot("rootButterflies");
                return recipes("rootButterflies.getMutations(false)", root == null ? null : root.getMutations(false));
            case "appeng.integration.modules.NEIHelpers.NEIWorldCraftingHandler":
                JsonObject flags = new JsonObject();
                for (AEFeature feature : new AEFeature[] {AEFeature.InWorldFluix, AEFeature.CertusQuartzWorldGen,
                    AEFeature.MeteoriteWorldGen, AEFeature.InWorldSingularity, AEFeature.InWorldPurification}) {
                    flags.addProperty(feature.name(), AEConfig.instance.isFeatureEnabled(feature));
                }
                return object("source", "AEConfig.isFeatureEnabled", "features", flags, "scope", "item_query");
            case "com.kuba6000.mobsinfo.nei.MobHandlerFishing":
                JsonObject pools = new JsonObject();
                for (String pool : new String[] {"fish", "junk", "treasure"}) {
                    List<?> values = ReflectionHelper.getPrivateValue(FishingHooks.class, null, pool);
                    pools.addProperty(pool, values.size());
                }
                return object("source", "FishingHooks", "loot_pools", pools);
            case "com.kuba6000.mobsinfo.nei.MobHandlerInfernal":
                Object core = invoke("atomicstryker.infernalmobs.common.InfernalMobsCore", "instance");
                JsonObject tiers = new JsonObject();
                for (String tier : new String[] {"Elite", "Ultra", "Infernal"}) {
                    tiers.addProperty(tier, ((Collection<?>) call(core, "getDropIdList" + tier)).size());
                }
                return object("source", "InfernalMobsCore", "loot_pools", tiers);
            default: return null;
        }
    }

    @SuppressWarnings("unchecked")
    static JsonObject shuttle(NativeCapture capture) throws ReflectiveOperationException, IOException {
        Object shuttle = field("de.katzenpapst.amunra.item.ARItems", "shuttleItem");
        Collection<?> recipes = (Collection<?>) Class.forName(HELPER)
            .getMethod("getAllRecipesFor", Item.class).invoke(null, shuttle);
        String owner = HELPER + ".getAllRecipesFor(shuttleItem)";
        if (recipes == null) {
            capture.coverage("amunra:shuttle", "partial", 0, "Native shuttle source unavailable",
                object("source_status", "unavailable"));
            return recipes(owner, null);
        }
        Class<?> api = Class.forName("micdoodle8.mods.galacticraft.api.recipe.INasaWorkbenchRecipe");
        int count = 0;
        for (Object recipe : recipes) {
            RecipeDeclaration entry = new RecipeDeclaration(capture, recipe);
            Map<Integer, ItemStack> grid = (Map<Integer, ItemStack>) api.getMethod("getRecipeInput").invoke(recipe);
            for (Map.Entry<Integer, ItemStack> slot : new TreeMap<>(grid).entrySet()) {
                entry.input("workbench", slot.getValue()).addProperty("grid_slot", slot.getKey());
            }
            entry.output(api.getMethod("getRecipeOutput").invoke(recipe));
            entry.emit("amunra:shuttle", "NASA Workbench Shuttle", owner, count++);
        }
        capture.coverage("amunra:shuttle", "partial", count, "Native shuttle workbench slots and nominal products");
        return recipes(owner, recipes);
    }

    private static JsonObject machine(String name, IMachineRecipeManager manager) {
        return recipes("ic2.api.recipe.Recipes." + name, manager == null ? null : manager.getRecipes());
    }

    private static JsonObject smelting(String name) throws ReflectiveOperationException {
        Object source = invoke("ganymedes01.etfuturum.recipes." + name, "smelting");
        return object("source", name + ".smelting", "declared_count",
            ((Map<?, ?>) source.getClass().getField("smeltingList").get(source)).size(), "blacklist_count",
            ((Map<?, ?>) source.getClass().getField("smeltingBlacklist").get(source)).size());
    }

    private static JsonObject crafting(String type) {
        int count = 0;
        for (Object recipe : CraftingManager.getInstance().getRecipeList()) {
            if (recipe.getClass().getName().equals(type)) count++;
        }
        return object("source", "CraftingManager", "recipe_class", type, "registry_count", count);
    }

    static JsonObject recipes(String source, Object entries) {
        if (entries == null) return object("source", source, "status", "absent");
        int count = entries instanceof Map<?, ?> map ? map.size() : ((Collection<?>) entries).size();
        return object("source", source, "registry_count", count);
    }

    private static Object field(String type, String name) throws ReflectiveOperationException {
        return Class.forName(type).getField(name).get(null);
    }

    private static Object invoke(String type, String method) throws ReflectiveOperationException {
        return Class.forName(type).getMethod(method).invoke(null);
    }

    private static Object call(Object owner, String method) throws ReflectiveOperationException {
        return owner.getClass().getMethod(method).invoke(owner);
    }
}
