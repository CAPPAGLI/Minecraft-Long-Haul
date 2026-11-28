package longhaul.runtime.mixin;

import com.google.gson.JsonDeserializationContext;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import java.lang.reflect.Type;
import java.util.Map;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Pseudo;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;

/**
 * Multiplies all TaCZ gun smith table recipe material counts by 5x at JSON
 * deserialization time (server/singleplayer data reload, synced to clients
 * over the network by GunSmithTableSerializer). For very large counts (>= 90)
 * of compressible ingots/gems/dusts, converts into equivalent storage blocks
 * so heavy recipes remain craftable with 5x-reduced player inventory stacks.
 */
@Pseudo
@Mixin(targets = "com.tacz.guns.resource.serialize.GunSmithTableIngredientSerializer", remap = false)
public abstract class TaczRecipeCostMixin {
    private static final int COST_MULTIPLIER = 5;
    private static final int COMPRESS_THRESHOLD = 90;

    private static final Map<String, String> COMPRESSIBLE_TAGS = Map.of(
        "forge:ingots/iron", "forge:storage_blocks/iron",
        "forge:ingots/copper", "forge:storage_blocks/copper",
        "forge:ingots/gold", "forge:storage_blocks/gold",
        "forge:gems/diamond", "forge:storage_blocks/diamond",
        "forge:gems/lapis", "forge:storage_blocks/lapis",
        "forge:gems/emerald", "forge:storage_blocks/emerald",
        "forge:ingots/netherite", "forge:storage_blocks/netherite",
        "forge:dusts/redstone", "forge:storage_blocks/redstone"
    );

    private static final Map<String, String> COMPRESSIBLE_ITEMS = Map.of(
        "minecraft:iron_ingot", "minecraft:iron_block",
        "minecraft:copper_ingot", "minecraft:copper_block",
        "minecraft:gold_ingot", "minecraft:gold_block",
        "minecraft:diamond", "minecraft:diamond_block",
        "minecraft:lapis_lazuli", "minecraft:lapis_block",
        "minecraft:emerald", "minecraft:emerald_block",
        "minecraft:netherite_ingot", "minecraft:netherite_block",
        "minecraft:redstone", "minecraft:redstone_block",
        "minecraft:coal", "minecraft:coal_block"
    );

    @Inject(method = "deserialize", at = @At("HEAD"), require = 0)
    private void longhaul$scaleTaczIngredient5x(
        JsonElement json,
        Type typeOfT,
        JsonDeserializationContext context,
        CallbackInfoReturnable<?> cir
    ) {
        if (json == null || !json.isJsonObject()) return;
        JsonObject obj = json.getAsJsonObject();
        if (obj.has("_longhaulScaled")) return;
        obj.addProperty("_longhaulScaled", true);

        int origCount = 1;
        if (obj.has("count")) {
            try {
                origCount = Math.max(1, obj.get("count").getAsInt());
            } catch (Throwable ignored) {
                origCount = 1;
            }
        }
        int scaledCount = Math.max(1, origCount * COST_MULTIPLIER);

        if (scaledCount >= COMPRESS_THRESHOLD && obj.has("item") && obj.get("item").isJsonObject()) {
            JsonObject itemObj = obj.getAsJsonObject("item");
            if (itemObj.has("tag") && itemObj.get("tag").isJsonPrimitive()) {
                String blockTag = COMPRESSIBLE_TAGS.get(itemObj.get("tag").getAsString());
                if (blockTag != null) {
                    itemObj.addProperty("tag", blockTag);
                    obj.addProperty("count", Math.max(1, Math.round(scaledCount / 9.0f)));
                    return;
                }
            }
            if (itemObj.has("item") && itemObj.get("item").isJsonPrimitive()) {
                String blockId = COMPRESSIBLE_ITEMS.get(itemObj.get("item").getAsString());
                if (blockId != null) {
                    itemObj.addProperty("item", blockId);
                    obj.addProperty("count", Math.max(1, Math.round(scaledCount / 9.0f)));
                    return;
                }
            }
        }

        obj.addProperty("count", scaledCount);
    }
}
