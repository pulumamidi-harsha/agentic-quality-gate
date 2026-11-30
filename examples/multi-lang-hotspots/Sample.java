import java.io.ObjectInputStream;
import java.security.MessageDigest;

public class Sample {
  private static final String apiKey = "java_live_api_key_1234567890";

  public void run(String userCmd) throws Exception {
    Runtime.getRuntime().exec(userCmd);
    MessageDigest.getInstance("MD5");
    new ObjectInputStream(System.in);
  }
}
