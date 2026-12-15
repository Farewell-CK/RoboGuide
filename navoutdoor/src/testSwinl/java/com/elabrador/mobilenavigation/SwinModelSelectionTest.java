package com.elabrador.mobilenavigation;

import org.junit.Test;
import static org.junit.Assert.*;

public class SwinModelSelectionTest {
    @Test public void switchingSourcesUsesOnlyTheTwoNavigationModels() {
        SwinlNpuEngine.Model phone = SwinlNpuEngine.selectModel(true);
        assertEquals(SwinlNpuEngine.Model.PHONE_SWIN_S, phone);
        assertEquals("models/swin-s-navigation-384.plan", phone.asset);
        assertEquals(15, phone.classes);
        SwinlNpuEngine.Model d455 = SwinlNpuEngine.selectModel(false);
        assertEquals(SwinlNpuEngine.Model.D455F, d455);
        assertEquals("models/swinl-navigation-384.plan", d455.asset);
        assertEquals(15, d455.classes);
        assertSame(phone, SwinlNpuEngine.selectModel(true));
        assertEquals(2, SwinlNpuEngine.Model.values().length);
    }

    @Test public void navigationLabelsStillUseTheMapillaryPalette() {
        int[] input = new int[15];
        int[] output = new int[15];
        for (int i = 0; i < input.length; i++) input[i] = i;
        NavigationSemanticLabels.toMapillary(input, output);
        assertArrayEquals(new int[] {6, 55, 52, 30, 3, 29, 19, 6, 6, 15, 13, 23, 11, 25, 27}, output);
    }
}
