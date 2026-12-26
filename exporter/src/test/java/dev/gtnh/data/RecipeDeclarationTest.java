package dev.gtnh.data;

import static org.junit.Assert.*;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import java.io.IOException;
import java.util.Collections;
import java.util.Set;
import org.junit.Test;

public class RecipeDeclarationTest {
    @Test
    public void selectsDisplayAdaptersWithoutNativeDuplicatesOrUsagePages() throws IOException {
        Set<String> catalogs = NeiCatalogCapture.catalogs();
        assertTrue(catalogs.contains("net.bdew.gendustry.nei.SamplerHandler"));
        assertTrue(catalogs.contains("codechicken.nei.recipe.FuelRecipeHandler"));
        assertTrue(catalogs.contains("forestry.factory.recipes.nei.NEIHandlerBottler"));
        assertFalse(catalogs.contains("forestry.factory.recipes.nei.NEIHandlerFermenter"));
        assertFalse(catalogs.contains("li.cil.oc.integration.nei.CallbackDocHandler"));
    }

    @Test
    public void separatesAbsentSourcesFromEmptyAndPopulatedRegistries() {
        JsonObject absent = CatalogSources.recipes("example", null);
        assertEquals("absent", absent.get("status").getAsString());
        assertFalse(absent.has("registry_count"));
        assertEquals(0, CatalogSources.recipes("example", Collections.emptyMap()).get("registry_count").getAsInt());
        assertEquals(1, CatalogSources.recipes("example", Collections.singletonList("recipe")).get("registry_count").getAsInt());
    }

    @Test
    public void doesNotInferYieldOrDiscardInvalidOutputEvidence() {
        JsonArray outputs = new JsonArray();
        JsonObject conditions = new JsonObject();
        RecipeDeclaration.addProduct(outputs, conditions, Jsons.object("resource_id", "r7", "amount", 4));
        RecipeDeclaration.addProduct(outputs, conditions, Jsons.object("resource_id", null, "amount", 3));
        RecipeDeclaration.addProduct(outputs, conditions, Jsons.object("resource_id", "r8", "amount", 0));
        assertEquals(1, outputs.size());
        assertTrue(outputs.get(0).getAsJsonObject().get("chance").isJsonNull());
        assertEquals(4, outputs.get(0).getAsJsonObject().get("amount").getAsInt());
        assertEquals(2, conditions.getAsJsonArray("unresolved_products").size());
    }
}
