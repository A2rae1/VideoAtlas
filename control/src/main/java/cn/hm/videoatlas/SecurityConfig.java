package cn.hm.videoatlas;

import com.nimbusds.jose.jwk.source.ImmutableSecret;
import jakarta.servlet.http.HttpServletResponse;
import java.nio.charset.StandardCharsets;
import javax.crypto.spec.SecretKeySpec;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.*;
import org.springframework.security.config.annotation.web.builders.HttpSecurity;
import org.springframework.security.config.http.SessionCreationPolicy;
import org.springframework.security.crypto.bcrypt.BCryptPasswordEncoder;
import org.springframework.security.oauth2.core.*;
import org.springframework.security.oauth2.jose.jws.MacAlgorithm;
import org.springframework.security.oauth2.jwt.*;
import org.springframework.security.web.SecurityFilterChain;

@Configuration
public class SecurityConfig {
  @Bean
  byte[] signingKey(@Value("${atlas.jwt}") String secret) {
    if (secret.length() < 32)
      throw new IllegalStateException("Set a project-owned ATLAS_JWT with at least 32 characters");
    return secret.getBytes(StandardCharsets.UTF_8);
  }

  @Bean
  JwtEncoder encoder(byte[] signingKey) {
    return new NimbusJwtEncoder(new ImmutableSecret<>(signingKey));
  }

  @Bean
  JwtDecoder decoder(byte[] signingKey) {
    var decoder =
        NimbusJwtDecoder.withSecretKey(new SecretKeySpec(signingKey, "HmacSHA256"))
            .macAlgorithm(MacAlgorithm.HS256)
            .build();
    decoder.setJwtValidator(JwtValidators.createDefaultWithIssuer("video-atlas"));
    return decoder;
  }

  @Bean
  BCryptPasswordEncoder passwords() {
    return new BCryptPasswordEncoder(11);
  }

  @Bean
  SecurityFilterChain chain(HttpSecurity http) throws Exception {
    return http.csrf(c -> c.disable())
        .sessionManagement(c -> c.sessionCreationPolicy(SessionCreationPolicy.STATELESS))
        .authorizeHttpRequests(
            c ->
                c.dispatcherTypeMatchers(
                        jakarta.servlet.DispatcherType.ASYNC, jakarta.servlet.DispatcherType.ERROR)
                    .permitAll()
                    .requestMatchers(
                        "/api/auth/**",
                        "/internal/**",
                        "/media/**",
                        "/actuator/health",
                        "/",
                        "/index.html",
                        "/*.js",
                        "/*.css",
                        "/favicon.ico",
                        "/favicon.svg")
                    .permitAll()
                    .requestMatchers("/actuator/**")
                    .denyAll()
                    .anyRequest()
                    .authenticated())
        .oauth2ResourceServer(
            c ->
                c.bearerTokenResolver(
                        request ->
                            request.getRequestURI().startsWith("/internal/")
                                ? null
                                : new org.springframework.security.oauth2.server.resource.web
                                        .DefaultBearerTokenResolver()
                                    .resolve(request))
                    .jwt(j -> {}))
        .exceptionHandling(
            c ->
                c.authenticationEntryPoint(
                    (req, res, e) -> res.sendError(HttpServletResponse.SC_UNAUTHORIZED)))
        .build();
  }
}
