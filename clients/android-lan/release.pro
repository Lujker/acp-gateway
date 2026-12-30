# We use the certificate builder only. EST enrollment, including its optional trust manager,
# is not part of this app. Keep it from being inlined and fail the release build if referenced.
-keep,allowshrinking class org.bouncycastle.est.** { *; }
-checkdiscard class org.bouncycastle.est.**
