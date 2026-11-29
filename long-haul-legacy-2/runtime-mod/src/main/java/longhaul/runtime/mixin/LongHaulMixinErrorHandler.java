package longhaul.runtime.mixin;

import org.spongepowered.asm.mixin.extensibility.IMixinConfig;
import org.spongepowered.asm.mixin.extensibility.IMixinErrorHandler;
import org.spongepowered.asm.mixin.extensibility.IMixinInfo;

/**
 * Failsafe error handler: if any camera @Redirect mod still conflicts with
 * Figura's CameraMixin at runtime, downgrade to WARN instead of crashing startup.
 */
public final class LongHaulMixinErrorHandler implements IMixinErrorHandler {
    @Override
    public ErrorAction onPrepareError(IMixinConfig config, Throwable th, IMixinInfo mixin, ErrorAction action) {
        return action;
    }

    @Override
    public ErrorAction onApplyError(String targetClassName, Throwable th, IMixinInfo mixin, ErrorAction action) {
        if (mixin != null && "org.figuramc.figura.mixin.render.CameraMixin".equals(mixin.getClassName())) {
            return ErrorAction.WARN;
        }
        return action;
    }
}
