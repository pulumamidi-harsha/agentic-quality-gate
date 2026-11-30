import java.security.MessageDigest

class Sample {
  val apiKey = "kotlin_live_api_key_1234567890"

  fun run(userCmd: String) {
    Runtime.getRuntime().exec(userCmd)
    MessageDigest.getInstance("SHA-1")
  }
}
