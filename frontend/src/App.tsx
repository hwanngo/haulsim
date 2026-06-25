import { Box, Container, Flex, Heading, Text } from '@chakra-ui/react'
import ImportButton from './components/ImportButton'
import AboutModal from './components/AboutModal'
import type { ImportResponse } from './types'

function App() {
  return (
    <Box className="app-backdrop" minH="100dvh">
      {/* Top brand bar — CAT yellow block with black wordmark, industrial and terse. */}
      <Box as="header" bg="cat.yellow" borderBottomWidth="2px" borderColor="ink">
        <Container maxW="5xl">
          <Flex align="center" gap="3" py="3">
            <Text as="span" bg="ink" color="cat.yellow" px="2" py="1" fontFamily="heading" fontSize="lg" fontWeight="700" lineHeight="1">
              AMT
            </Text>
            <Text as="span" color="ink" fontFamily="heading" fontSize="xl" fontWeight="700" lineHeight="1" letterSpacing="tight">
              CYCLE WORKBENCH
            </Text>
            {/* Secondary action (outline on yellow) — doesn't compete with the
                primary CAT-yellow CTA in the import card. */}
            <AboutModal />
          </Flex>
        </Container>
      </Box>

      <Container maxW="5xl" py={{ base: 10, md: 16 }}>
        <Box maxW="2xl" mx="auto">
          <Heading as="h1" fontFamily="heading" fontWeight="700" fontSize="2xl" lineHeight="1" letterSpacing="tight" color="ink">
            Import Raw Data
          </Heading>
          <Text mt="2" fontSize="md" color="muted">
            Import raw telemetry files and generate simulation files.
          </Text>

          <Box mt="6">
            {/*
              NOTE (M12): The backend exposes a separate Export API
              (/api/sites, /api/export, /api/export/status|events|download)
              that currently has NO frontend consumer — the UI only drives the
              import + per-import export flow via ImportButton below. The export
              API is intentionally retained for now; if it is ever surfaced,
              build the UI here.
            */}
            <ImportButton
              onImportComplete={(_data: ImportResponse) => {
                // Import/export completion is reflected in ImportButton's own UI
                // (status + download buttons). No additional handling needed here.
              }}
            />
          </Box>
        </Box>
      </Container>
    </Box>
  )
}

export default App
