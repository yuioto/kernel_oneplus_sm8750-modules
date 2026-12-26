// SPDX-License-Identifier: GPL-2.0-only
import java.io.BufferedReader;
import java.io.FileReader;
import java.nio.ByteBuffer;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Arrays;
import java.util.Locale;
import java.util.TimeZone;

public final class HummerProbe {
    private static void require(boolean value) {
        if (!value) {
            throw new AssertionError();
        }
    }

    public static void main(String[] args) throws Exception {
        boolean nobody = false;
        try (BufferedReader status = new BufferedReader(new FileReader("/proc/self/status"))) {
            String line;
            while ((line = status.readLine()) != null) {
                if (line.startsWith("Uid:")) {
                    nobody = line.trim().equals("Uid:\t65534\t65534\t65534\t65534");
                }
            }
        }
        require(nobody);
        require("Dalvik".equals(System.getProperty("java.vm.name")));
        require("aarch64".equals(System.getProperty("os.arch")));
        require(Locale.forLanguageTag("zh-CN").getDisplayCountry(Locale.US).equals("China"));
        require(TimeZone.getTimeZone("Asia/Shanghai").getOffset(0) == 28800000);
        ByteBuffer buf = ByteBuffer.allocateDirect(4096);
        int[] output = new int[8];
        Thread worker = new Thread(() -> {
            for (int i = 0; i < output.length; ++i) {
                output[i] = buf.putInt(i * 4, 1 << i).getInt(i * 4);
            }
        });
        worker.start();
        worker.join();
        require(Arrays.equals(output, new int[] {1, 2, 4, 8, 16, 32, 64, 128}));
        Path tmp = Files.createTempFile("hummer", ".tmp");
        try {
            Files.write(tmp, new byte[] {2, 4, 8, 11});
            require(Arrays.equals(Files.readAllBytes(tmp), new byte[] {2, 4, 8, 11}));
        } finally {
            Files.delete(tmp);
        }
        System.out.println("PKR110_VM ART uid=65534 bits=64 icu=zh-CN tz=Asia/Shanghai thread=ok tmp=ok");
    }
}
