package longhaul.runtime.mixin;

import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Pseudo;

/**
 * Early client marker mixin targeting net.minecraft.client.Minecraft (priority = 1)
 * so LongHaulMixinPlugin.preApply executes before net.minecraft.client.Camera is loaded
 * and lowers Figura's CameraMixin priority to run before camera @Redirect mods.
 */
@Pseudo
@Mixin(targets = "net.minecraft.client.Minecraft", priority = 1, remap = false)
public abstract class FiguraCameraCompatMixin {}
