# Política de seguridad

## Versiones con soporte

| Versión | Soporte |
|---|---|
| 0.25 | Sí |
| Anteriores | No |

## Cómo reportar una vulnerabilidad

**No abras un Issue público.** Usa el reporte privado de GitHub: pestaña **Security** del repositorio, botón **Report a vulnerability**.

Incluye, si puedes:

- versión de apkit, sistema operativo y versiones de Python, JDK y Build-Tools;
- pasos para reproducir el problema y qué impacto tiene;
- cómo se ejecutaba el servidor (`--local` o red local, con o sin `APKIT_TOKEN`).

No adjuntes tokens, keystores ni la carpeta `data/`.

## Modelo de uso previsto

apkit es una herramienta para tu propio equipo o una red local de confianza.

- **No la expongas a Internet.** Usa HTTP sin TLS: el token, la cookie, el código y los APK viajan sin cifrar.
- Para un solo equipo, usa `--local`.
- En red local, define `APKIT_TOKEN` y limita el puerto en el firewall. Sin token, cualquiera que alcance el puerto puede usar el servidor.
- Los logs de compilación pueden incluir rutas de herramientas de tu equipo.
- Los APK se firman con una clave de depuración. No compartas `data/`, que contiene el keystore por defecto.

Las limitaciones descritas arriba son conocidas. Sí interesan los fallos que permitan saltarse la autenticación o la comprobación de origen, leer o escribir archivos fuera de las carpetas previstas, o ejecutar comandos en el equipo que corre el servidor.
