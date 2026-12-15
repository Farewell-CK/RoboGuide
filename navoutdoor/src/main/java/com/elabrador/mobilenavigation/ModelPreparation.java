package com.elabrador.mobilenavigation;

import java.io.File;
import java.io.IOException;
import java.util.concurrent.Callable;
import java.util.function.BooleanSupplier;

/** Shared only for preparation. Each session owns its own buffers and engine. */
public final class ModelPreparation {
    private ModelPreparation() {}

    // A fragment can disappear during native compilation. Check the next owner's
    // lifecycle again after waiting, before opening its snapshot of the cache.
    static synchronized void prepare(BooleanSupplier current, Callable<Void> work) throws Exception {
        if (current.getAsBoolean()) work.call();
    }

    /** Keep the complete NNAPI directory, including the driver's files and ready markers. */
    public static File cache(File legacy, File privateRoot) throws IOException {
        File target = new File(privateRoot, legacy.getName());
        if (target.isDirectory()) return target;
        if (legacy.isDirectory()) {
            if (legacy.renameTo(target) || target.isDirectory()) return target;
            // Keep usable artifacts on filesystems where an atomic move is unavailable.
            if (legacy.isDirectory()) return legacy;
        }
        if (!target.mkdirs() && !target.isDirectory()) throw new IOException("Cannot prepare " + target);
        return target;
    }
}
