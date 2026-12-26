package dev.gtnh.data;

import static dev.gtnh.data.Jsons.object;

import appeng.api.AEApi;
import appeng.items.parts.ItemFacade;
import appeng.recipes.game.FacadeRecipe;
import java.io.IOException;
import java.util.List;
import net.minecraft.entity.player.EntityPlayer;
import net.minecraft.inventory.Container;
import net.minecraft.inventory.InventoryCrafting;
import net.minecraft.item.Item;
import net.minecraft.item.ItemStack;
import net.minecraft.item.crafting.CraftingManager;

final class FacadeCapture {
    private static final String FAMILY = "appliedenergistics2:facade";
    private static final int[] ANCHORS = {1, 3, 5, 7};
    private final NativeCapture capture;

    FacadeCapture(NativeCapture capture) { this.capture = capture; }

    // Use the client's populated facade catalog after NEI has enumerated the item
    void capture() throws IOException {
        Item item = AEApi.instance().definitions().items().facade().maybeItem().orNull();
        ItemStack anchor = AEApi.instance().definitions().parts().cableAnchor().maybeStack(1).orNull();
        if (!(item instanceof ItemFacade facade) || anchor == null) {
            capture.coverage(FAMILY, "partial", 0, "Facade item or cable anchor unavailable",
                object("source_status", "unavailable"));
            return;
        }
        List<?> recipes = CraftingManager.getInstance().getRecipeList();
        InventoryCrafting grid = new InventoryCrafting(new Container() {
            @Override
            public boolean canInteractWith(EntityPlayer player) { return false; }
        }, 3, 3);
        int count = 0;
        int rejected = 0;
        int registrations = 0;
        for (int i = 0; i < recipes.size(); i++) {
            if (!(recipes.get(i) instanceof FacadeRecipe recipe)) continue;
            registrations++;
            for (ItemStack example : facade.getFacades()) {
                ItemStack texture = facade.getTextureItem(example.copy());
                if (texture == null) {
                    rejected++;
                    continue;
                }
                for (int slot : ANCHORS) grid.setInventorySlotContents(slot, anchor.copy());
                grid.setInventorySlotContents(4, texture.copy());
                ItemStack result = recipe.getCraftingResult(grid);
                if (result == null) {
                    rejected++;
                    continue;
                }
                RecipeDeclaration entry = new RecipeDeclaration(capture, recipe);
                entry.conditions.addProperty("crafting_manager_index", i);
                for (int slot : ANCHORS) entry.input("cable_anchor", anchor).addProperty("grid_slot", slot);
                entry.input("texture", texture).addProperty("grid_slot", 4);
                entry.output(result);
                entry.emit(FAMILY, "Cable Facade", "ItemFacade.getFacades", count++);
            }
        }
        capture.coverage(FAMILY, "partial", count, "Registered FacadeRecipe results for catalog textures",
            object("source_status", "available", "registrations", registrations, "rejected_examples", rejected));
    }
}
