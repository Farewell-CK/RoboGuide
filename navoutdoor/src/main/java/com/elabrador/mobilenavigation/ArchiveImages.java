package com.elabrador.mobilenavigation;

import android.graphics.Bitmap;
import java.io.ByteArrayOutputStream;
import java.io.DataOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.zip.CRC32;
import java.util.zip.Deflater;
import java.util.zip.DeflaterOutputStream;

final class ArchiveImages {
    static byte[] jpeg(byte[] rgb, int width, int height, int stride) {
        int[] pixels = RgbPreviewPixels.convert(rgb, width, height, stride, 1);
        Bitmap image = Bitmap.createBitmap(pixels, width, height, Bitmap.Config.ARGB_8888);
        try (ByteArrayOutputStream out = new ByteArrayOutputStream()) {
            if (!image.compress(Bitmap.CompressFormat.JPEG, 80, out)) {
                throw new IllegalStateException("JPEG encoding failed");
            }
            return out.toByteArray();
        } catch (IOException error) {
            throw new IllegalStateException(error);
        } finally {
            image.recycle();
        }
    }

    /** Writes tightly packed RGB8 without color or alpha conversion. */
    static byte[] png(byte[] rgb, int width, int height) {
        if (width <= 0 || height <= 0 || rgb == null || width * (long) height != rgb.length / 3L ||
                rgb.length % 3 != 0) {
            throw new IllegalArgumentException("Invalid PNG RGB8 frame size");
        }
        ByteArrayOutputStream compressed = new ByteArrayOutputStream();
        Deflater deflater = new Deflater(Deflater.BEST_SPEED);
        try {
            try (DeflaterOutputStream zlib = new DeflaterOutputStream(compressed, deflater)) {
                int stride = width * 3;
                byte[] row = new byte[stride + 1];
                row[0] = 1; // PNG Sub filter, using the corresponding channel of the previous pixel.
                for (int start = 0; start < rgb.length; start += stride) {
                    System.arraycopy(rgb, start, row, 1, 3);
                    for (int x = 3; x < stride; x++) {
                        row[x + 1] = (byte) (rgb[start + x] - rgb[start + x - 3]);
                    }
                    zlib.write(row);
                }
            }
            ByteArrayOutputStream png = new ByteArrayOutputStream();
            DataOutputStream output = new DataOutputStream(png);
            output.writeLong(0x89504e470d0a1a0aL);
            ByteArrayOutputStream header = new ByteArrayOutputStream(13);
            DataOutputStream ihdr = new DataOutputStream(header);
            ihdr.writeInt(width);
            ihdr.writeInt(height);
            ihdr.write(new byte[]{8, 2, 0, 0, 0}); // RGB8, standard compression and filters, no interlace.
            writeChunk(output, "IHDR", header.toByteArray());
            writeChunk(output, "IDAT", compressed.toByteArray());
            writeChunk(output, "IEND", new byte[0]);
            return png.toByteArray();
        } catch (IOException error) {
            throw new IllegalStateException("PNG encoding failed", error);
        } finally {
            deflater.end();
        }
    }

    private static void writeChunk(DataOutputStream stream, String name, byte[] payload) throws IOException {
        byte[] type = name.getBytes(StandardCharsets.US_ASCII);
        CRC32 crc = new CRC32();
        crc.update(type);
        crc.update(payload);
        stream.writeInt(payload.length);
        stream.write(type);
        stream.write(payload);
        stream.writeInt((int) crc.getValue());
    }
}
