"""Run after materializing the R020 catalog."""
import unittest
from backend import dong_study_catalog as catalog, solar_ld_engine as engine
from backend.default_load_cache import default_payload
from backend.licl_patek_klomfar import pressure_kpa
from backend.published_artifacts import manifest
from backend.regional_temperature import select_temperature


class ReleaseTest(unittest.TestCase):
    def test_equilibrium(self):
        # F-Chart P_LiClH2O worked example, SI units and mass fraction.
        self.assertAlmostEqual(pressure_kpa(.40,50),2.606,places=3)
        for x,t,p in [(.38,20,.49185454),(.38,25,.68476373),(.36,25,.80914057)]:
            block=engine.absorber_block(31,70,.020,engine.moist_air_enthalpy(31,.020),
                                        101.325,.2,.4,t,x,.7)
            self.assertAlmostEqual(pressure_kpa(x,t),p,places=7)
            self.assertAlmostEqual(block['w_eq'],.622*p/(101.325-p),places=9)

    def test_inventory(self):
        m=manifest()
        self.assertEqual(m['checked'],702)
        self.assertEqual(len(m['loads'])+m['infeasible'],702)
        self.assertEqual(m['sources'],catalog.source_hashes())

    def test_medium_office(self):
        for city,temp,area in [('manila_tmy',70,1110.8),('hanoi_tmyx',65,1298.2)]:
            p=dict(default_payload(city,'office_medium'),studyProfile=catalog.PROFILE,
                   targetSolarShare=100,tesReturnTemp=45,collectorType='evacuated')
            res=select_temperature(p)
            self.assertEqual(res['temperatureSelection']['selectedRegenTemp'],temp)
            self.assertEqual(res['best']['collectorArea'],area)
            self.assertEqual(res['best']['unmetHours'],2)
            self.assertTrue(res['best']['targetAchieved'])
            if city=='hanoi_tmyx':
                self.assertEqual(res['temperatureSelection']['candidates'][2]['status'],'infeasible')


if __name__=='__main__':
    unittest.main()
