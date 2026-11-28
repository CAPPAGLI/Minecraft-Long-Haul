package longhaul.runtime.mixin;

import java.util.ArrayList;
import java.util.List;
import net.minecraft.world.InteractionResult;
import net.minecraft.world.item.ItemStack;
import net.minecraftforge.items.IItemHandler;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Pseudo;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;

/**
 * Replaces Quark's non-atomic SortingHandler.setInventory with an atomic,
 * stack-limit-aware implementation so chest sorting never wipes items when
 * stack sizes are reduced (5x reduction) or when SlotItemHandler containers
 * reject oversized stacks on insertItem().
 *
 * Compiled against Forge 1.20.1 SRG client JAR:
 *   ItemStack.EMPTY           -> f_41583_
 *   ItemStack.isEmpty()       -> m_41619_()
 *   ItemStack.getCount()      -> m_41613_()
 *   ItemStack.setCount(int)   -> m_41764_(int)
 *   ItemStack.getMaxStackSize -> m_41741_()
 *   ItemStack.copy()          -> m_41777_()
 */
@Pseudo
@Mixin(targets = "org.violetmoon.quark.base.handler.SortingHandler", remap = false)
public abstract class QuarkSortingSafetyMixin {
    private static boolean longhaul$isLocked(int slot, int[] locked) {
        if (locked == null) return false;
        for (int i : locked) {
            if (slot == i) return true;
        }
        return false;
    }

    private static int longhaul$countItems(List<ItemStack> stacks) {
        int total = 0;
        for (ItemStack s : stacks) {
            if (s != null && !s.m_41619_()) total += s.m_41613_();
        }
        return total;
    }

    private static List<ItemStack> longhaul$splitToValidStacks(List<ItemStack> rawStacks, IItemHandler inventory, List<Integer> unlockedSlots) {
        int minSlotLimit = Integer.MAX_VALUE;
        for (int slot : unlockedSlots) {
            int lim = inventory.getSlotLimit(slot);
            if (lim > 0 && lim < minSlotLimit) minSlotLimit = lim;
        }
        if (minSlotLimit == Integer.MAX_VALUE) minSlotLimit = 64;

        List<ItemStack> out = new ArrayList<>();
        for (ItemStack s : rawStacks) {
            if (s == null || s.m_41619_()) continue;
            int maxAllowed = Math.max(1, Math.min(s.m_41741_(), minSlotLimit));
            int rem = s.m_41613_();
            while (rem > 0) {
                int take = Math.min(rem, maxAllowed);
                ItemStack part = s.m_41777_();
                part.m_41764_(take);
                out.add(part);
                rem -= take;
            }
        }
        return out;
    }

    private static boolean longhaul$insertAnywhere(IItemHandler inventory, List<Integer> slots, ItemStack stack) {
        ItemStack rem = stack.m_41777_();
        for (int slot : slots) {
            if (rem.m_41619_()) return true;
            if (!inventory.isItemValid(slot, rem)) continue;
            rem = inventory.insertItem(slot, rem, false);
        }
        return rem.m_41619_();
    }

    @Inject(method = "setInventory", at = @At("HEAD"), cancellable = true, require = 0)
    private static void longhaul$atomicSafeSetInventory(
        IItemHandler inventory,
        List<ItemStack> stacks,
        int iStart,
        int iEnd,
        int[] lockedSlots,
        CallbackInfoReturnable<InteractionResult> cir
    ) {
        if (inventory == null || stacks == null) return;
        int end = Math.min(iEnd, inventory.getSlots());
        int start = Math.max(0, iStart);

        List<Integer> unlockedSlots = new ArrayList<>();
        List<ItemStack> snapshot = new ArrayList<>();
        for (int i = start; i < end; i++) {
            if (longhaul$isLocked(i, lockedSlots)) continue;
            unlockedSlots.add(i);
            ItemStack inSlot = inventory.getStackInSlot(i);
            snapshot.add(inSlot.m_41619_() ? ItemStack.f_41583_ : inSlot.m_41777_());
            if (!inSlot.m_41619_()) {
                ItemStack simExtract = inventory.extractItem(i, inSlot.m_41613_(), true);
                if (simExtract.m_41619_() || simExtract.m_41613_() != inSlot.m_41613_()) {
                    // Container refuses clean extraction (e.g. locked/custom SlotItemHandler); leave untouched.
                    cir.setReturnValue(InteractionResult.SUCCESS);
                    return;
                }
            }
        }

        if (unlockedSlots.isEmpty()) {
            cir.setReturnValue(InteractionResult.SUCCESS);
            return;
        }

        List<ItemStack> normalized = longhaul$splitToValidStacks(stacks, inventory, unlockedSlots);
        if (normalized.size() > unlockedSlots.size()) {
            // Splitting oversized stacks exceeds available slots; abort BEFORE deleting anything.
            cir.setReturnValue(InteractionResult.SUCCESS);
            return;
        }

        if (longhaul$countItems(snapshot) != longhaul$countItems(normalized)) {
            // Safety guard: never proceed if sorted count disagrees with original snapshot count.
            cir.setReturnValue(InteractionResult.SUCCESS);
            return;
        }

        for (int k = 0; k < normalized.size(); k++) {
            int slot = unlockedSlots.get(k);
            ItemStack target = normalized.get(k);
            if (!inventory.isItemValid(slot, target) || target.m_41613_() > inventory.getSlotLimit(slot)) {
                cir.setReturnValue(InteractionResult.SUCCESS);
                return;
            }
        }

        // Extract all unlocked slots and capture exact extracted items for failsafe rollback.
        List<ItemStack> extractedBackup = new ArrayList<>();
        boolean extractFailed = false;
        for (int k = 0; k < unlockedSlots.size(); k++) {
            int slot = unlockedSlots.get(k);
            ItemStack cur = inventory.getStackInSlot(slot);
            if (cur.m_41619_()) continue;
            ItemStack pulled = inventory.extractItem(slot, Math.max(cur.m_41613_(), inventory.getSlotLimit(slot)), false);
            if (!pulled.m_41619_()) {
                extractedBackup.add(pulled);
            }
            if (!inventory.getStackInSlot(slot).m_41619_()) {
                extractFailed = true;
                break;
            }
        }

        if (extractFailed) {
            for (ItemStack back : extractedBackup) {
                longhaul$insertAnywhere(inventory, unlockedSlots, back);
            }
            cir.setReturnValue(InteractionResult.SUCCESS);
            return;
        }

        List<ItemStack> leftovers = new ArrayList<>();
        for (int k = 0; k < normalized.size(); k++) {
            int slot = unlockedSlots.get(k);
            ItemStack rem = inventory.insertItem(slot, normalized.get(k).m_41777_(), false);
            if (!rem.m_41619_()) {
                leftovers.add(rem);
            }
        }

        for (ItemStack extra : leftovers) {
            if (!longhaul$insertAnywhere(inventory, unlockedSlots, extra)) {
                // Full rollback: clear any newly inserted items and restore original snapshot.
                for (int slot : unlockedSlots) {
                    ItemStack cur = inventory.getStackInSlot(slot);
                    if (!cur.m_41619_()) {
                        inventory.extractItem(slot, Math.max(cur.m_41613_(), inventory.getSlotLimit(slot)), false);
                    }
                }
                for (int k = 0; k < unlockedSlots.size(); k++) {
                    ItemStack orig = snapshot.get(k);
                    if (orig.m_41619_()) continue;
                    ItemStack rem = inventory.insertItem(unlockedSlots.get(k), orig.m_41777_(), false);
                    if (!rem.m_41619_()) {
                        longhaul$insertAnywhere(inventory, unlockedSlots, rem);
                    }
                }
                cir.setReturnValue(InteractionResult.SUCCESS);
                return;
            }
        }

        cir.setReturnValue(InteractionResult.SUCCESS);
    }
}
