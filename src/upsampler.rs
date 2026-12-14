use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyBytes;

#[pyclass]
pub struct Upsampler {
    last: i64,
    s1z1: i64,
    s1z2: i64,
    s2z1: i64,
    s2z2: i64,
    nz1: i64,
    nz2: i64,
    nz3: i64,
    nz4: i64,
    strength: i64,
    treble: i64,
    resonance: i64,
    filter_strength: i64,
    saturation: i64,
}

impl Default for Upsampler {
    fn default() -> Self {
        Self {
            last: 0,
            s1z1: 0,
            s1z2: 0,
            s2z1: 0,
            s2z2: 0,
            nz1: 0,
            nz2: 0,
            nz3: 0,
            nz4: 0,
            strength: 50,
            treble: 50,
            resonance: 50,
            filter_strength: 50,
            saturation: 50,
        }
    }
}

#[pymethods]
impl Upsampler {
    #[new]
    fn new() -> Self {
        Self::default()
    }

    #[getter]
    fn strength(&self) -> i64 {
        self.strength
    }

    #[setter]
    fn set_strength(&mut self, value: i64) {
        self.strength = value.clamp(0, 200);
    }

    #[getter]
    fn treble(&self) -> i64 {
        self.treble
    }

    #[setter]
    fn set_treble(&mut self, value: i64) {
        self.treble = value.clamp(0, 200);
    }

    #[getter]
    fn resonance(&self) -> i64 {
        self.resonance
    }

    #[setter]
    fn set_resonance(&mut self, value: i64) {
        self.resonance = value.clamp(0, 200);
    }

    #[getter]
    fn filter_strength(&self) -> i64 {
        self.filter_strength
    }

    #[setter]
    fn set_filter_strength(&mut self, value: i64) {
        self.filter_strength = value.clamp(0, 200);
    }

    #[getter]
    fn saturation(&self) -> i64 {
        self.saturation
    }

    #[setter]
    fn set_saturation(&mut self, value: i64) {
        self.saturation = value.clamp(0, 200);
    }

    fn reset(&mut self) {
        self.last = 0;
        self.s1z1 = 0;
        self.s1z2 = 0;
        self.s2z1 = 0;
        self.s2z2 = 0;
        self.nz1 = 0;
        self.nz2 = 0;
        self.nz3 = 0;
        self.nz4 = 0;
    }

    fn set_param(&mut self, name: &str, value: i64) -> PyResult<()> {
        let value = value.clamp(0, 200);
        match name {
            "strength" => self.strength = value,
            "treble" => self.treble = value,
            "resonance" => self.resonance = value,
            "filter_strength" => self.filter_strength = value,
            "saturation" => self.saturation = value,
            _ => {
                return Err(PyValueError::new_err(format!(
                    "Parámetro Upsampler desconocido: {name}"
                )))
            }
        }
        Ok(())
    }

    fn process<'py>(&mut self, py: Python<'py>, in_data: &[u8]) -> PyResult<Bound<'py, PyBytes>> {
        let complete_len = in_data.len() / 2 * 2;
        let samples = in_data[..complete_len]
            .chunks_exact(2)
            .map(|bytes| i16::from_le_bytes([bytes[0], bytes[1]]) as i64)
            .collect::<Vec<_>>();
        let output = py.allow_threads(|| {
            let mut output = Vec::with_capacity(samples.len() * 4);
            self.process_samples(&samples, &mut output);
            output
        });
        let mut bytes = Vec::with_capacity(output.len() * 2);
        for sample in output {
            bytes.extend_from_slice(&(sample as i16).to_le_bytes());
        }
        Ok(PyBytes::new_bound(py, &bytes))
    }
}

impl Upsampler {
    fn process_samples(&mut self, samples: &[i64], output: &mut Vec<i64>) {
        let d_strength = self.strength - 50;
        let d_treble = self.treble - 50;
        let d_res = self.resonance - 50;
        let d_filt = self.filter_strength - 50;
        let d_sat = self.saturation - 50;

        let a2_val = 12000 + d_res * if d_res < 0 { 100 } else { 25 };
        let g_comp = 1024 + d_sat * if d_sat < 0 { 6 } else { 1 };
        let b0 = 1974;
        let b1 = 3948;
        let b2 = 1974;
        let a1 = -15871;
        let f_mix = 16384 + d_filt * 128;

        let n1_b0 = 11160;
        let n1_b1 = -11540;
        let n1_b2 = 11160;
        let n1_a1 = -11540;
        let n1_a2 = 8000;
        let n2_b0 = 8000;
        let n2_b1 = 0;
        let n2_b2 = 8000;
        let n2_a1 = -12000;
        let n2_a2 = 6000;

        let b_val = 50
            + if d_treble < 0 {
                d_treble
            } else {
                (d_treble >> 2) + (d_treble >> 4)
            };

        for &current in samples {
            for phase in 0..4 {
                let sample = self.last + ((current - self.last) * phase >> 2);

                let v1 = (sample * b0 + self.s1z1) >> 14;
                self.s1z1 = sample * b1 - a1 * v1 + self.s1z2;
                self.s1z2 = sample * b2 - a2_val * v1;

                let v2 = (v1 * b0 + self.s2z1) >> 14;
                self.s2z1 = v1 * b1 - a1 * v2 + self.s2z2;
                self.s2z2 = v1 * b2 - a2_val * v2;

                let vn1 = v2 - ((n1_a1 * self.nz1 + n1_a2 * self.nz2) >> 14);
                let o_n1 = (n1_b0 * vn1 + n1_b1 * self.nz1 + n1_b2 * self.nz2) >> 14;
                self.nz2 = self.nz1;
                self.nz1 = vn1;

                let vn2 = o_n1 - ((n2_a1 * self.nz3 + n2_a2 * self.nz4) >> 14);
                let o_n2 = (n2_b0 * vn2 + n2_b1 * self.nz3 + n2_b2 * self.nz4) >> 14;
                self.nz4 = self.nz3;
                self.nz3 = vn2;

                let filtered = (o_n2 * f_mix) >> 14;
                let final_sample = filtered + (filtered >> 2) + (filtered * b_val >> 7);
                let compensated = (final_sample * g_comp) >> 10;
                output.push(compensated.clamp(i16::MIN as i64, i16::MAX as i64));
            }
            self.last = current;
        }
        let _ = d_strength;
    }
}

#[cfg(test)]
mod tests {
    use super::Upsampler;

    #[test]
    fn procesa_cada_muestra_a_cuatro_fases_y_conserva_estado() {
        let mut upsampler = Upsampler::default();
        let mut first = Vec::new();
        upsampler.process_samples(&[1000, -1000], &mut first);
        assert_eq!(first.len(), 8);

        let mut second = Vec::new();
        upsampler.process_samples(&[0], &mut second);
        assert_eq!(second.len(), 4);

        upsampler.reset();
        assert_eq!(upsampler.last, 0);
        assert_eq!(upsampler.s1z1, 0);
    }

    #[test]
    fn parametros_se_limitan_al_rango_definido_por_el_script() {
        let mut upsampler = Upsampler::default();
        upsampler.set_strength(500);
        assert_eq!(upsampler.strength, 200);
        upsampler.set_saturation(-1);
        assert_eq!(upsampler.saturation, 0);
    }
}
