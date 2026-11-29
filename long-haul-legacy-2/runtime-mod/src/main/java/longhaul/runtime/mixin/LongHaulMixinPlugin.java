package longhaul.runtime.mixin;

import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.util.List;
import java.util.Set;
import net.minecraftforge.fml.loading.FMLLoader;
import org.objectweb.asm.tree.ClassNode;
import org.spongepowered.asm.mixin.MixinEnvironment;
import org.spongepowered.asm.mixin.Mixins;
import org.spongepowered.asm.mixin.extensibility.IMixinConfig;
import org.spongepowered.asm.mixin.extensibility.IMixinConfigPlugin;
import org.spongepowered.asm.mixin.extensibility.IMixinInfo;

/**
 * Conditionally applies optional mod compatibility/safety mixins and ensures
 * Figura's CameraMixin applies before camera @Redirect mods on 1.20.1.
 */
public final class LongHaulMixinPlugin implements IMixinConfigPlugin {
    private static boolean figuraPriorityAdjusted = false;

    @Override
    public boolean shouldApplyMixin(String targetClassName, String mixinClassName) {
        if (mixinClassName.endsWith("WorldMapRegistryMixin")) {
            return hasMod("xaeroworldmap");
        }
        if (mixinClassName.endsWith("MinimapRegistryMixin")) {
            return hasMod("xaerominimap");
        }
        if (mixinClassName.endsWith("DhChunkyAccessorMixin")) {
            return hasMod("distanthorizons") && hasMod("chunky");
        }
        if (mixinClassName.endsWith("YabnObjectFastMixin") || mixinClassName.endsWith("YabnArrayFastMixin")) {
            return hasMod("com_teamresourceful_yabn") || hasMod("heracles");
        }
        if (mixinClassName.endsWith("QuarkSortingSafetyMixin")) {
            return hasMod("quark");
        }
        if (mixinClassName.endsWith("TaczRecipeCostMixin")) {
            return hasMod("tacz");
        }
        if (mixinClassName.endsWith("FiguraCameraCompatMixin")) {
            return hasMod("figura");
        }
        return true;
    }

    private static boolean hasMod(String modId) {
        try {
            return FMLLoader.getLoadingModList() != null &&
                FMLLoader.getLoadingModList().getModFileById(modId) != null;
        } catch (Throwable ignored) {
            return false;
        }
    }

    @Override
    public void onLoad(String mixinPackage) {
        if (hasMod("figura")) {
            try {
                Mixins.registerErrorHandlerClass("longhaul.runtime.mixin.LongHaulMixinErrorHandler");
            } catch (Throwable ignored) {}
        }
    }

    @Override
    public String getRefMapperConfig() { return null; }

    @Override
    public void acceptTargets(Set<String> myTargets, Set<String> otherTargets) {}

    @Override
    public List<String> getMixins() { return null; }

    @Override
    public void preApply(String targetClassName, ClassNode targetClass, String mixinClassName, IMixinInfo mixinInfo) {
        if (!figuraPriorityAdjusted && mixinClassName != null && mixinClassName.endsWith("FiguraCameraCompatMixin")) {
            figuraPriorityAdjusted = true;
            lowerFiguraCameraMixinPriority();
        }
    }

    @Override
    public void postApply(String targetClassName, ClassNode targetClass, String mixinClassName, IMixinInfo mixinInfo) {}

    private static void lowerFiguraCameraMixinPriority() {
        try {
            Object transformer = MixinEnvironment.getCurrentEnvironment().getActiveTransformer();
            if (transformer == null) return;
            Field procField = findField(transformer.getClass(), "processor");
            if (procField == null) return;
            procField.setAccessible(true);
            Object processor = procField.get(transformer);
            if (processor == null) return;

            for (String listFieldName : new String[]{"configs", "pendingConfigs"}) {
                Field listField = findField(processor.getClass(), listFieldName);
                if (listField == null) continue;
                listField.setAccessible(true);
                Object listObj = listField.get(processor);
                if (!(listObj instanceof List<?> cfgList)) continue;
                for (Object cfg : cfgList) {
                    if (!(cfg instanceof IMixinConfig imCfg)) continue;
                    if (!"figura-common.mixins.json".equals(imCfg.getName())) continue;
                    Method getMixinsFor = cfg.getClass().getDeclaredMethod("getMixinsFor", String.class);
                    getMixinsFor.setAccessible(true);
                    Object mixinsObj = getMixinsFor.invoke(cfg, "net.minecraft.client.Camera");
                    if (!(mixinsObj instanceof List<?> mList)) continue;
                    for (Object mInfo : mList) {
                        if (mInfo instanceof IMixinInfo info &&
                            "org.figuramc.figura.mixin.render.CameraMixin".equals(info.getClassName())) {
                            Field prioField = findField(mInfo.getClass(), "priority");
                            if (prioField != null) {
                                prioField.setAccessible(true);
                                int cur = prioField.getInt(mInfo);
                                if (cur > 10) {
                                    prioField.setInt(mInfo, 10);
                                }
                            }
                        }
                    }
                }
            }
        } catch (Throwable ignored) {}
    }

    private static Field findField(Class<?> cls, String name) {
        for (Class<?> c = cls; c != null; c = c.getSuperclass()) {
            try {
                return c.getDeclaredField(name);
            } catch (NoSuchFieldException ignored) {}
        }
        return null;
    }
}
